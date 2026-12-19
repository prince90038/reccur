"""Integration tests for Phase 7 merchant normalization, dedupe, merge, and persistence."""

from collections.abc import Generator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from alembic import command
from reccur.db import Payment, ProcessedEmail, Subscription, SubscriptionEvent, create_db_engine
from reccur.db.session import get_database_url
from reccur.persistence import compute_net_spend, normalize_merchant, persist_extraction
from reccur.schemas import EmailType, ExtractedItem, ExtractionResult, Frequency

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def db_engine():
    alembic_cfg = Config(str(REPO_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", get_database_url())
    command.upgrade(alembic_cfg, "head")
    engine = create_db_engine(get_database_url())
    yield engine
    engine.dispose()


@pytest.fixture()
def session(db_engine) -> Generator[Session, None, None]:
    connection = db_engine.connect()
    transaction = connection.begin()
    connection.execute(
        text(
            "TRUNCATE payments, subscription_events, subscriptions, "
            "processed_emails, review_queue RESTART IDENTITY CASCADE"
        )
    )
    sess = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield sess
    finally:
        sess.close()
        transaction.rollback()
        connection.close()


def _item(**overrides: object) -> ExtractedItem:
    base: dict[str, object] = {
        "merchant": "Disney+ Hotstar",
        "plan_name": "Super",
        "account_hint": "HDFC-4821",
        "amount": Decimal("249.00"),
        "currency": "INR",
        "frequency": Frequency.QUARTERLY,
        "event_date": date(2026, 4, 1),
        "next_renewal_date": date(2026, 6, 30),
        "confidence": 0.96,
    }
    base.update(overrides)
    return ExtractedItem(**base)


def test_normalize_merchant_collapses_variants() -> None:
    assert normalize_merchant("Hotstar") == "disney+ hotstar"
    assert normalize_merchant("  Disney+  Hotstar Pvt. Ltd. ") == "disney+ hotstar"
    assert normalize_merchant("Netflix India Billing") == "netflix"
    assert normalize_merchant("Spotify AB") == "spotify"
    assert normalize_merchant("Jio Fiber") == "jiofiber"
    assert normalize_merchant("Apple iCloud+") == "apple icloud+"
    assert normalize_merchant("Apple Music") == "apple music"


def test_running_pipeline_twice_is_idempotent(session: Session) -> None:
    ext = ExtractionResult(email_type=EmailType.RECEIPT, items=[_item()])

    first = persist_extraction(
        session,
        email_id="e_idem_1",
        content_hash="h" * 64,
        received_date=date(2026, 4, 1),
        extraction=ext,
    )
    second = persist_extraction(
        session,
        email_id="e_idem_1",
        content_hash="h" * 64,
        received_date=date(2026, 4, 1),
        extraction=ext,
    )

    assert first.outcome == "persisted"
    assert first.payments_inserted == 1
    assert second.outcome == "duplicate_email_id"
    assert session.execute(select(func.count()).select_from(Subscription)).scalar_one() == 1
    assert session.execute(select(func.count()).select_from(Payment)).scalar_one() == 1


def test_same_content_hash_with_different_email_id_is_deduped(session: Session) -> None:
    ext = ExtractionResult(email_type=EmailType.RECEIPT, items=[_item()])

    persist_extraction(
        session,
        email_id="e_orig",
        content_hash="dup_hash".ljust(64, "0"),
        received_date=date(2026, 4, 1),
        extraction=ext,
    )
    second = persist_extraction(
        session,
        email_id="e_forwarded_copy",
        content_hash="dup_hash".ljust(64, "0"),
        received_date=date(2026, 4, 1),
        extraction=ext,
    )

    assert second.outcome == "duplicate_content_hash"
    assert session.execute(select(func.count()).select_from(Subscription)).scalar_one() == 1
    assert session.execute(select(func.count()).select_from(Payment)).scalar_one() == 1
    assert session.execute(select(func.count()).select_from(ProcessedEmail)).scalar_one() == 2


def test_price_hike_creates_one_subscription_and_one_event(session: Session) -> None:
    initial = ExtractionResult(
        email_type=EmailType.RECEIPT,
        items=[_item(merchant="Hotstar", amount=Decimal("249.00"), event_date=date(2026, 1, 1))],
    )
    hiked = ExtractionResult(
        email_type=EmailType.RECEIPT,
        items=[
            _item(
                merchant="Disney+ Hotstar Pvt Ltd",
                amount=Decimal("299.00"),
                event_date=date(2026, 4, 1),
            )
        ],
    )

    persist_extraction(
        session,
        email_id="e_old",
        content_hash="1" * 64,
        received_date=date(2026, 1, 1),
        extraction=initial,
    )
    res = persist_extraction(
        session,
        email_id="e_new",
        content_hash="2" * 64,
        received_date=date(2026, 4, 1),
        extraction=hiked,
    )

    assert res.events_inserted == 1
    subs = session.execute(select(Subscription)).scalars().all()
    assert len(subs) == 1
    assert subs[0].amount == Decimal("299.00")
    assert subs[0].first_seen == date(2026, 1, 1)
    assert subs[0].last_charge_date == date(2026, 4, 1)

    events = session.execute(select(SubscriptionEvent)).scalars().all()
    assert len(events) == 1
    assert events[0].event_type == "price_change"
    assert events[0].old_amount == Decimal("249.00")
    assert events[0].new_amount == Decimal("299.00")


def test_receipt_and_bank_alert_within_two_days_collapse_to_one_charge(session: Session) -> None:
    receipt = ExtractionResult(
        email_type=EmailType.RECEIPT,
        items=[_item(amount=Decimal("299.00"), event_date=date(2026, 4, 1))],
    )
    upi_alert = ExtractionResult(
        email_type=EmailType.RECEIPT,
        items=[
            _item(
                merchant="Hotstar",
                amount=Decimal("299.00"),
                event_date=date(2026, 4, 2),
                account_hint="hdfc-4821",
            )
        ],
    )
    next_cycle = ExtractionResult(
        email_type=EmailType.RECEIPT,
        items=[_item(amount=Decimal("299.00"), event_date=date(2026, 7, 1))],
    )

    persist_extraction(
        session,
        email_id="e_rcpt",
        content_hash="a" * 64,
        received_date=date(2026, 4, 1),
        extraction=receipt,
    )
    alert_res = persist_extraction(
        session,
        email_id="e_upi",
        content_hash="b" * 64,
        received_date=date(2026, 4, 2),
        extraction=upi_alert,
    )
    next_res = persist_extraction(
        session,
        email_id="e_next",
        content_hash="c" * 64,
        received_date=date(2026, 7, 1),
        extraction=next_cycle,
    )

    assert alert_res.payments_inserted == 0
    assert alert_res.payments_deduped == 1
    assert next_res.payments_inserted == 1
    assert session.execute(select(func.count()).select_from(Payment)).scalar_one() == 2


def test_refund_nets_against_charge_and_preserves_last_charge_date(session: Session) -> None:
    charge = ExtractionResult(
        email_type=EmailType.RECEIPT,
        items=[_item(amount=Decimal("499.00"), event_date=date(2026, 4, 1))],
    )
    refund = ExtractionResult(
        email_type=EmailType.REFUND,
        items=[_item(amount=Decimal("200.00"), event_date=date(2026, 4, 5))],
    )

    persist_extraction(
        session,
        email_id="e_charge",
        content_hash="d" * 64,
        received_date=date(2026, 4, 1),
        extraction=charge,
    )
    persist_extraction(
        session,
        email_id="e_refund",
        content_hash="e" * 64,
        received_date=date(2026, 4, 5),
        extraction=refund,
    )

    sub = session.execute(select(Subscription)).scalar_one()
    assert sub.last_charge_date == date(2026, 4, 1)
    assert sub.amount == Decimal("499.00")
    assert compute_net_spend(session) == {"INR": Decimal("299.00")}


def test_cancellation_without_currency_matches_existing_subscription(session: Session) -> None:
    charge = ExtractionResult(
        email_type=EmailType.RECEIPT,
        items=[_item(merchant="Netflix", plan_name="Standard", account_hint=None)],
    )
    cancel = ExtractionResult(
        email_type=EmailType.CANCELLATION,
        items=[
            _item(
                merchant="Netflix",
                plan_name="Standard",
                account_hint=None,
                amount=None,
                currency=None,
                event_date=date(2026, 5, 1),
            )
        ],
    )

    persist_extraction(
        session,
        email_id="e_nf_1",
        content_hash="f" * 64,
        received_date=date(2026, 4, 1),
        extraction=charge,
    )
    persist_extraction(
        session,
        email_id="e_nf_2",
        content_hash="g" * 64,
        received_date=date(2026, 5, 1),
        extraction=cancel,
    )

    subs = session.execute(select(Subscription)).scalars().all()
    assert len(subs) == 1
    assert subs[0].status == "cancelled"
    assert subs[0].last_charge_date == date(2026, 4, 1)
