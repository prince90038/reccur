"""Tests for deterministic insights and opt-in cached AI brief (0 live LLM calls)."""

from __future__ import annotations

from collections.abc import Generator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from alembic import command
from reccur.api import create_app
from reccur.api.deps import get_chat_model, get_db, get_insights_cache_path
from reccur.chat_agent import ModelTurn
from reccur.db import create_db_engine
from reccur.db.models import Payment, ReviewQueueItem, Subscription, SubscriptionEvent
from reccur.db.session import get_database_url
from reccur.insights import build_insights_snapshot

REPO_ROOT = Path(__file__).resolve().parent.parent


class FakeInsightModel:
    """Deterministic fake ChatModelClient tracking invocation count."""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: int = 0
        self.last_tools: list[dict[str, Any]] | None = None

    def invoke(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelTurn:
        self.calls += 1
        self.last_tools = tools
        return ModelTurn(text=self.reply)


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


def _seed_sample_data(session: Session) -> None:
    s1 = Subscription(
        merchant="netflix",
        display_name="Netflix",
        plan_name="Mobile",
        account_hint="HDFC-1111",
        currency="INR",
        amount=Decimal("149.00"),
        frequency="monthly",
        status="active",
        first_seen=date(2026, 6, 1),
        last_charge_date=date(2026, 8, 28),
        next_renewal_date=date(2026, 9, 5),
    )
    s2 = Subscription(
        merchant="netflix",
        display_name="Netflix",
        plan_name="Mobile",
        account_hint="2222",
        currency="INR",
        amount=Decimal("149.00"),
        frequency="monthly",
        status="active",
        first_seen=date(2026, 6, 15),
        last_charge_date=date(2026, 8, 28),
        next_renewal_date=date(2026, 9, 28),
    )
    s3 = Subscription(
        merchant="icloud",
        display_name="Apple iCloud+",
        plan_name="2TB",
        account_hint="HDFC-1111",
        currency="INR",
        amount=Decimal("749.00"),
        frequency="monthly",
        status="active",
        first_seen=date(2026, 1, 1),
        last_charge_date=date(2026, 6, 1),  # stale relative to 2026-09-01 (>45d)
        next_renewal_date=date(2026, 9, 20),
    )
    session.add_all([s1, s2, s3])
    session.flush()
    session.add(
        Payment(
            subscription_id=s1.id,
            event_type="failed",
            amount=Decimal("149.00"),
            currency="INR",
            occurred_on=date(2026, 8, 29),
            source_email_id="email_fail_1",
            item_index=0,
        )
    )
    session.add(
        SubscriptionEvent(
            subscription_id=s1.id,
            event_type="price_change",
            old_amount=Decimal("119.00"),
            new_amount=Decimal("149.00"),
            occurred_on=date(2026, 8, 20),
            source_email_id="email_price_1",
        )
    )
    session.add(
        ReviewQueueItem(
            email_id="email_review_1",
            extracted_json=[{"merchant": "Unknown App"}],
            reason="low_confidence",
            resolved=False,
        )
    )
    session.flush()


def test_build_insights_snapshot_detects_all_signals(db_session: Session) -> None:
    _seed_sample_data(db_session)
    snap = build_insights_snapshot(db_session, as_of=date(2026, 9, 1))

    assert snap.facts["active_subscription_count"] == 3
    assert snap.facts["upcoming_7d_count"] == 1
    assert snap.facts["upcoming_30d_count"] == 3
    assert len(snap.facts["possible_duplicates"]) == 1
    assert snap.facts["possible_duplicates"][0]["merchant"] == "Netflix"
    assert snap.facts["possible_duplicates"][0]["count"] == 2
    assert len(snap.facts["stale_subscriptions"]) == 1
    assert snap.facts["stale_subscriptions"][0]["merchant"] == "Apple iCloud+"
    assert len(snap.facts["failed_payments"]) == 1
    assert len(snap.facts["recent_events"]) == 1
    assert snap.facts["data_quality"]["pending_review_count"] == 1

    categories = {h.category for h in snap.highlights}
    assert {
        "duplicates",
        "failed_payment",
        "price_change",
        "stale",
        "upcoming",
        "concentration",
        "review",
    }.issubset(categories)


def test_insights_api_caches_ai_brief_and_flags_ungrounded_numbers(
    db_session: Session,
    tmp_path: Path,
) -> None:
    _seed_sample_data(db_session)
    app = create_app()
    fake_model = FakeInsightModel(
        "- Netflix appears 2 times at INR 149.00; check card hints.\n"
        "- There are 1 renewals in the next 7 days and 3 within 30 days.\n"
        "- A hallucinated amount of INR 9999 should be flagged."
    )
    cache_path = tmp_path / "insights_cache.json"

    def _override_db() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_chat_model] = lambda: fake_model
    app.dependency_overrides[get_insights_cache_path] = lambda: cache_path

    client = TestClient(app)

    # GET /insights must be deterministic with 0 LLM calls.
    det = client.get("/insights", params={"as_of": "2026-09-01"})
    assert det.status_code == 200
    assert fake_model.calls == 0
    snap_hash = det.json()["snapshot_hash"]
    assert len(det.json()["highlights"]) >= 4

    budget_before = app.state.daily_budget.remaining()

    # First POST /insights/ai invokes the model once and validates numbers.
    first = client.post("/insights/ai", json={"as_of": "2026-09-01"})
    assert first.status_code == 200
    body1 = first.json()
    assert body1["cached"] is False
    assert body1["snapshot_hash"] == snap_hash
    assert len(body1["bullets"]) == 3
    assert body1["ungrounded_numbers"] == ["9999"]
    assert fake_model.calls == 1
    assert fake_model.last_tools == []
    assert app.state.daily_budget.remaining() == budget_before - 1

    # Second POST /insights/ai hits cache: 0 new model calls, 0 budget spent.
    second = client.post("/insights/ai", json={"as_of": "2026-09-01"})
    assert second.status_code == 200
    body2 = second.json()
    assert body2["cached"] is True
    assert fake_model.calls == 1
    assert app.state.daily_budget.remaining() == budget_before - 1

    # force_refresh bypasses cache and re-calls the model.
    third = client.post("/insights/ai", json={"as_of": "2026-09-01", "force_refresh": True})
    assert third.status_code == 200
    assert third.json()["cached"] is False
    assert fake_model.calls == 2
    assert app.state.daily_budget.remaining() == budget_before - 2
