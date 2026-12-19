"""Integration tests for PostgreSQL schema, constraints, and repositories."""

from collections.abc import Generator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from reccur.db import (
    Payment,
    ProcessedEmail,
    ReviewQueueItem,
    Subscription,
    SubscriptionEvent,
    create_db_engine,
    enqueue_review_item,
    get_database_url,
    insert_payment,
    insert_subscription_event,
    upsert_processed_email,
    upsert_subscription,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def db_engine():
    """Apply Alembic migrations to the target Postgres database and yield an engine."""
    alembic_cfg = Config(str(REPO_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", get_database_url())
    command.upgrade(alembic_cfg, "head")
    engine = create_db_engine(get_database_url())
    yield engine
    engine.dispose()


@pytest.fixture()
def session(db_engine) -> Generator[Session, None, None]:
    """Yield a transactional session that rolls back after each test."""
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


def test_all_five_tables_exist(db_engine) -> None:
    tables = set(inspect(db_engine).get_table_names())
    assert {
        "subscriptions",
        "payments",
        "subscription_events",
        "processed_emails",
        "review_queue",
    }.issubset(tables)


def test_upsert_subscription_dedupes_with_null_plan_and_account_hint(session: Session) -> None:
    first = upsert_subscription(
        session,
        merchant="spotify",
        display_name="Spotify",
        currency="INR",
        plan_name=None,
        account_hint=None,
        amount=Decimal("119.00"),
        frequency="monthly",
        first_seen=date(2026, 1, 10),
    )
    second = upsert_subscription(
        session,
        merchant="spotify",
        display_name="Spotify",
        currency="INR",
        plan_name=None,
        account_hint=None,
        amount=Decimal("149.00"),
        frequency="monthly",
        first_seen=date(2026, 2, 10),
    )

    assert second.id == first.id
    assert second.amount == Decimal("149.00")
    count = session.execute(select(func.count()).select_from(Subscription)).scalar_one()
    assert count == 1


def test_raw_duplicate_subscription_with_nulls_violates_unique_constraint(session: Session) -> None:
    session.add(
        Subscription(
            merchant="notion",
            display_name="Notion",
            currency="EUR",
            plan_name=None,
            account_hint=None,
            amount=Decimal("10.00"),
            frequency="monthly",
            status="active",
            first_seen=date(2026, 1, 1),
        )
    )
    session.flush()

    session.add(
        Subscription(
            merchant="notion",
            display_name="Notion Duplicate",
            currency="EUR",
            plan_name=None,
            account_hint=None,
            amount=Decimal("10.00"),
            frequency="monthly",
            status="active",
            first_seen=date(2026, 1, 2),
        )
    )
    with pytest.raises(IntegrityError):
        session.flush()


def test_insert_payment_idempotent_on_email_and_item_index(session: Session) -> None:
    sub = upsert_subscription(
        session,
        merchant="apple icloud+",
        display_name="Apple iCloud+",
        currency="INR",
        plan_name="50GB",
        account_hint="VISA-4242",
        amount=Decimal("75.00"),
        frequency="monthly",
        first_seen=date(2026, 3, 1),
    )

    first = insert_payment(
        session,
        subscription_id=sub.id,
        event_type="charge",
        amount=Decimal("75.00"),
        currency="INR",
        occurred_on=date(2026, 3, 1),
        source_email_id="email_multi_01",
        item_index=0,
    )
    duplicate = insert_payment(
        session,
        subscription_id=sub.id,
        event_type="charge",
        amount=Decimal("75.00"),
        currency="INR",
        occurred_on=date(2026, 3, 1),
        source_email_id="email_multi_01",
        item_index=0,
    )
    second_item = insert_payment(
        session,
        subscription_id=sub.id,
        event_type="charge",
        amount=Decimal("99.00"),
        currency="INR",
        occurred_on=date(2026, 3, 1),
        source_email_id="email_multi_01",
        item_index=1,
    )

    assert first is not None
    assert duplicate is None
    assert second_item is not None
    assert second_item.id != first.id
    count = session.execute(select(func.count()).select_from(Payment)).scalar_one()
    assert count == 2


def test_payment_amount_must_be_positive(session: Session) -> None:
    sub = upsert_subscription(
        session,
        merchant="netflix",
        display_name="Netflix",
        currency="INR",
        first_seen=date(2026, 1, 1),
    )
    session.add(
        Payment(
            subscription_id=sub.id,
            event_type="refund",
            amount=Decimal("-499.00"),
            currency="INR",
            occurred_on=date(2026, 1, 5),
            source_email_id="email_bad_amt",
            item_index=0,
        )
    )
    with pytest.raises(IntegrityError):
        session.flush()


def test_subscription_event_and_processed_email_and_review_queue(session: Session) -> None:
    sub = upsert_subscription(
        session,
        merchant="disney+ hotstar",
        display_name="Disney+ Hotstar",
        currency="INR",
        plan_name="Super",
        amount=Decimal("299.00"),
        frequency="quarterly",
        first_seen=date(2026, 1, 1),
    )
    event = insert_subscription_event(
        session,
        subscription_id=sub.id,
        event_type="price_change",
        old_amount=Decimal("249.00"),
        new_amount=Decimal("299.00"),
        occurred_on=date(2026, 4, 1),
        source_email_id="email_price_01",
    )
    assert event.id is not None

    first_proc = upsert_processed_email(
        session,
        email_id="email_price_01",
        content_hash="a" * 64,
        pipeline_version="v1",
        classification="price_change",
        outcome="persisted",
    )
    second_proc = upsert_processed_email(
        session,
        email_id="email_price_01",
        content_hash="a" * 64,
        pipeline_version="v2",
        classification="price_change",
        outcome="reprocessed",
    )
    assert second_proc.email_id == first_proc.email_id
    assert second_proc.outcome == "reprocessed"
    assert session.execute(select(func.count()).select_from(ProcessedEmail)).scalar_one() == 1

    review_1 = enqueue_review_item(
        session,
        email_id="email_multi_01",
        extracted_json=[{"merchant": "Apple"}],
        reason="multi_item_receipt",
    )
    review_2 = enqueue_review_item(
        session,
        email_id="email_multi_01",
        extracted_json=[{"merchant": "Apple Changed"}],
        reason="low_confidence",
    )
    assert review_2.id == review_1.id
    assert review_2.reason == "multi_item_receipt"
    assert session.execute(select(func.count()).select_from(ReviewQueueItem)).scalar_one() == 1
    assert session.execute(select(func.count()).select_from(SubscriptionEvent)).scalar_one() == 1
