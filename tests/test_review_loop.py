"""Integration tests for the Phase 10 human-in-the-loop review queue and graph re-entry."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from alembic import command
from reccur.api import create_app
from reccur.api.deps import get_db
from reccur.db import Payment, ReviewQueueItem, Subscription, create_db_engine
from reccur.db.repositories import enqueue_review_item, upsert_processed_email
from reccur.db.session import get_database_url
from reccur.pipeline import revalidate_item
from reccur.schemas import EmailType, ExtractedItem, Frequency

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
def db_session(db_engine) -> Generator[Session, None, None]:
    connection = db_engine.connect()
    transaction = connection.begin()
    connection.execute(
        text(
            "TRUNCATE payments, subscription_events, subscriptions, "
            "processed_emails, review_queue RESTART IDENTITY CASCADE"
        )
    )
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    with TestClient(app) as test_client:
        yield test_client


def _seed_review_row(
    session: Session,
    *,
    email_id: str,
    reason: str,
    items: list[dict[str, object]],
    classification: str = "receipt",
) -> ReviewQueueItem:
    upsert_processed_email(
        session,
        email_id=email_id,
        content_hash=email_id.ljust(64, "x")[:64],
        pipeline_version="phase7_v1",
        classification=classification,
        outcome="review_queue",
        processed_at=datetime(2026, 5, 1, tzinfo=UTC),
    )
    row = enqueue_review_item(
        session,
        email_id=email_id,
        extracted_json=items,
        reason=reason,
    )
    session.commit()
    return row


def test_revalidate_item_reenters_graph_at_validate_node() -> None:
    item = ExtractedItem(
        merchant="Apple iCloud+",
        plan_name="50GB",
        account_hint="VISA-4242",
        amount=Decimal("75.00"),
        currency="INR",
        frequency=Frequency.MONTHLY,
        event_date=date(2026, 5, 1),
        next_renewal_date=date(2026, 6, 1),
        confidence=0.40,
    )
    state = revalidate_item(
        email_id="rv_graph_1",
        email_type=EmailType.RECEIPT,
        item=item,
        received_date=datetime(2026, 5, 1, tzinfo=UTC),
    )
    assert state["outcome"] == "ready"
    assert state["trace"] == ["validate", "finalize"]
    assert state["validation_errors"] == []
    assert state["extraction"].items[0].confidence == 1.0


def test_three_item_receipt_keep_two_drop_one_and_second_submit_returns_409(
    client: TestClient,
    db_session: Session,
) -> None:
    row = _seed_review_row(
        db_session,
        email_id="apple_bundle_001",
        reason="multi_item_receipt",
        items=[
            {
                "merchant": "Apple iCloud+",
                "plan_name": "50GB",
                "account_hint": "VISA-4242",
                "amount": "75.00",
                "currency": "INR",
                "frequency": "monthly",
                "event_date": "2026-05-01",
                "next_renewal_date": "2026-06-01",
                "confidence": 0.90,
            },
            {
                "merchant": "Apple Music",
                "plan_name": "Individual",
                "account_hint": "VISA-4242",
                "amount": "99.00",
                "currency": "INR",
                "frequency": "monthly",
                "event_date": "2026-05-01",
                "next_renewal_date": "2026-06-01",
                "confidence": 0.90,
            },
            {
                "merchant": "One-Time Movie Rental",
                "plan_name": None,
                "account_hint": "VISA-4242",
                "amount": "199.00",
                "currency": "INR",
                "frequency": "one_time",
                "event_date": "2026-05-01",
                "next_renewal_date": None,
                "confidence": 0.60,
            },
        ],
    )

    listed = client.get("/review", params={"resolved": False})
    assert listed.status_code == 200
    assert [r["id"] for r in listed.json()] == [row.id]

    edit_payload = {
        "resolved_by": "reviewer",
        "email_type": "receipt",
        "items": [
            {
                "merchant": "Apple iCloud+",
                "plan_name": "50GB",
                "account_hint": "VISA-4242",
                "amount": "75.00",
                "currency": "INR",
                "frequency": "monthly",
                "event_date": "2026-05-01",
                "next_renewal_date": "2026-06-01",
                "confidence": 0.50,
            },
            {
                "merchant": "Apple Music",
                "plan_name": "Individual",
                "account_hint": "VISA-4242",
                "amount": "99.00",
                "currency": "INR",
                "frequency": "monthly",
                "event_date": "2026-05-01",
                "next_renewal_date": "2026-06-01",
                "confidence": 0.50,
            },
        ],
    }
    first = client.post(f"/review/{row.id}/edit", json=edit_payload)
    assert first.status_code == 200
    assert first.json()["items_persisted"] == 2
    assert first.json()["payments_inserted"] == 2
    assert first.json()["resolved"] is True

    subs = db_session.execute(select(Subscription).order_by(Subscription.merchant)).scalars().all()
    assert [s.merchant for s in subs] == ["apple icloud+", "apple music"]

    payments = db_session.execute(select(Payment).order_by(Payment.item_index)).scalars().all()
    assert [(p.source_email_id, p.item_index, p.amount) for p in payments] == [
        ("apple_bundle_001", 0, Decimal("75.00")),
        ("apple_bundle_001", 1, Decimal("99.00")),
    ]

    # Second submit (edit / approve / drop) MUST return 409 Conflict!
    assert client.post(f"/review/{row.id}/edit", json=edit_payload).status_code == 409
    assert client.post(f"/review/{row.id}/approve").status_code == 409
    assert client.post(f"/review/{row.id}/drop").status_code == 409
    assert db_session.execute(select(func.count()).select_from(Payment)).scalar_one() == 2


def test_approve_and_drop_and_404(client: TestClient, db_session: Session) -> None:
    low_conf = _seed_review_row(
        db_session,
        email_id="low_conf_001",
        reason="low_confidence",
        items=[
            {
                "merchant": "Spotify",
                "plan_name": "Individual",
                "account_hint": None,
                "amount": "119.00",
                "currency": "INR",
                "frequency": "monthly",
                "event_date": "2026-05-01",
                "next_renewal_date": "2026-05-31",
                "confidence": 0.42,
            }
        ],
    )
    dropped = _seed_review_row(
        db_session,
        email_id="drop_001",
        reason="validation_failed",
        items=[],
    )

    approve_resp = client.post(f"/review/{low_conf.id}/approve", json={"resolved_by": "qa"})
    assert approve_resp.status_code == 200
    assert approve_resp.json()["payments_inserted"] == 1

    drop_resp = client.post(f"/review/{dropped.id}/drop", json={"resolved_by": "qa"})
    assert drop_resp.status_code == 200
    assert drop_resp.json()["items_persisted"] == 0

    assert client.post("/review/999999/approve").status_code == 404


def test_invalid_edit_rolls_back_and_leaves_review_unresolved(
    client: TestClient,
    db_session: Session,
) -> None:
    row = _seed_review_row(
        db_session,
        email_id="rollback_001",
        reason="multi_item_receipt",
        items=[
            {
                "merchant": "Netflix",
                "plan_name": "Standard",
                "amount": "499.00",
                "currency": "INR",
                "frequency": "monthly",
                "event_date": "2026-05-01",
                "confidence": 0.8,
            }
        ],
    )
    # First item is valid, second item violates plausibility (event_date > 30d after email).
    bad_edit = {
        "resolved_by": "reviewer",
        "email_type": "receipt",
        "items": [
            {
                "merchant": "Netflix",
                "plan_name": "Standard",
                "amount": "499.00",
                "currency": "INR",
                "frequency": "monthly",
                "event_date": "2026-05-01",
                "confidence": 0.9,
            },
            {
                "merchant": "Spotify",
                "plan_name": "Duo",
                "amount": "149.00",
                "currency": "INR",
                "frequency": "monthly",
                "event_date": "2027-05-01",
                "confidence": 0.9,
            },
        ],
    }
    resp = client.post(f"/review/{row.id}/edit", json=bad_edit)
    assert resp.status_code == 422

    # Transaction rolled back: NO subscriptions or payments persisted, row still unresolved.
    assert db_session.execute(select(func.count()).select_from(Subscription)).scalar_one() == 0
    assert db_session.execute(select(func.count()).select_from(Payment)).scalar_one() == 0
    refreshed = db_session.get(ReviewQueueItem, row.id)
    assert refreshed is not None and refreshed.resolved is False
