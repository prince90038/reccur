"""Tests for Phase 11 SQL chat tools, custom LangGraph agent, grounding check, and POST /chat."""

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
from reccur.api.deps import get_chat_model, get_db
from reccur.chat_agent import ModelTurn, find_ungrounded_numbers, run_chat
from reccur.chat_tools import (
    find_stale_subscriptions,
    get_review_candidates,
    get_subscription_details,
    get_totals_per_currency,
    get_upcoming_payments,
    list_active_subscriptions,
)
from reccur.db import create_db_engine
from reccur.db.session import get_database_url
from reccur.persistence import persist_extraction
from reccur.schemas import EmailType, ExtractedItem, ExtractionResult, Frequency

REPO_ROOT = Path(__file__).resolve().parent.parent
AS_OF = date(2026, 6, 1)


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


def _seed_dataset(session: Session) -> None:
    # 1. Disney+ Hotstar: INR 249 -> 299 quarterly (recent price_change, upcoming June 15)
    persist_extraction(
        session,
        email_id="c1",
        content_hash="1" * 64,
        received_date=date(2026, 1, 1),
        extraction=ExtractionResult(
            email_type=EmailType.RECEIPT,
            items=[
                ExtractedItem(
                    merchant="Disney+ Hotstar",
                    plan_name="Super",
                    account_hint="HDFC-4821",
                    amount=Decimal("249.00"),
                    currency="INR",
                    frequency=Frequency.QUARTERLY,
                    event_date=date(2026, 1, 1),
                    next_renewal_date=date(2026, 4, 1),
                    confidence=0.95,
                )
            ],
        ),
    )
    persist_extraction(
        session,
        email_id="c2",
        content_hash="2" * 64,
        received_date=date(2026, 5, 15),
        extraction=ExtractionResult(
            email_type=EmailType.RECEIPT,
            items=[
                ExtractedItem(
                    merchant="Disney+ Hotstar",
                    plan_name="Super",
                    account_hint="HDFC-4821",
                    amount=Decimal("299.00"),
                    currency="INR",
                    frequency=Frequency.QUARTERLY,
                    event_date=date(2026, 5, 15),
                    next_renewal_date=date(2026, 6, 15),
                    confidence=0.95,
                )
            ],
        ),
    )
    # 2. ChatGPT Plus: USD 20 monthly, active, long-running (>180 days since 2025-11-01)
    persist_extraction(
        session,
        email_id="c3",
        content_hash="3" * 64,
        received_date=date(2025, 11, 1),
        extraction=ExtractionResult(
            email_type=EmailType.RECEIPT,
            items=[
                ExtractedItem(
                    merchant="ChatGPT Plus",
                    plan_name="Plus",
                    account_hint="VISA-8812",
                    amount=Decimal("20.00"),
                    currency="USD",
                    frequency=Frequency.MONTHLY,
                    event_date=date(2025, 11, 1),
                    next_renewal_date=date(2026, 6, 20),
                    confidence=0.97,
                )
            ],
        ),
    )
    # 3. Spotify: INR 119 monthly, last charged 2026-03-01 -> 92 days ago (> 45d = STALE!)
    persist_extraction(
        session,
        email_id="c4",
        content_hash="4" * 64,
        received_date=date(2026, 3, 1),
        extraction=ExtractionResult(
            email_type=EmailType.RECEIPT,
            items=[
                ExtractedItem(
                    merchant="Spotify",
                    plan_name="Individual",
                    account_hint=None,
                    amount=Decimal("119.00"),
                    currency="INR",
                    frequency=Frequency.MONTHLY,
                    event_date=date(2026, 3, 1),
                    next_renewal_date=date(2026, 4, 1),
                    confidence=0.94,
                )
            ],
        ),
    )
    # 4. Netflix: INR 499 monthly, CANCELLED
    persist_extraction(
        session,
        email_id="c5",
        content_hash="5" * 64,
        received_date=date(2026, 5, 1),
        extraction=ExtractionResult(
            email_type=EmailType.CANCELLATION,
            items=[
                ExtractedItem(
                    merchant="Netflix",
                    plan_name="Standard",
                    amount=Decimal("499.00"),
                    currency="INR",
                    frequency=Frequency.MONTHLY,
                    event_date=date(2026, 5, 1),
                    confidence=0.95,
                )
            ],
        ),
    )
    session.flush()


class ScriptedChatModel:
    """Deterministic fake chat model that calls one scripted tool then replies from its result."""

    def __init__(self, tool_name: str, tool_args: dict[str, Any], answer_fn) -> None:
        self._tool_name = tool_name
        self._tool_args = tool_args
        self._answer_fn = answer_fn
        self._step = 0

    def invoke(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelTurn:
        if self._step == 0:
            self._step += 1
            return ModelTurn(tool_calls=[{"name": self._tool_name, "args": self._tool_args}])
        tool_result = messages[-1]["result"]
        return ModelTurn(text=self._answer_fn(tool_result))


def test_sql_tools_match_expected_data(db_session: Session) -> None:
    _seed_dataset(db_session)

    active = list_active_subscriptions(db_session)
    assert len(active) == 3
    assert {s["merchant"] for s in active} == {"disney+ hotstar", "chatgpt plus", "spotify"}

    upcoming = get_upcoming_payments(db_session, days=30, as_of=AS_OF)
    assert [s["merchant"] for s in upcoming] == ["disney+ hotstar", "chatgpt plus"]

    totals = {row["currency"]: row for row in get_totals_per_currency(db_session)}
    # INR active: Hotstar 299*4=1196 + Spotify 119*12=1428 = 2624.00/yr, 218.67/mo
    assert totals["INR"]["yearly_recurring"] == "2624.00"
    assert totals["INR"]["monthly_recurring"] == "218.67"
    # USD active: ChatGPT 20*12=240.00/yr, 20.00/mo
    assert totals["USD"]["yearly_recurring"] == "240.00"
    assert totals["USD"]["monthly_recurring"] == "20.00"

    stale = find_stale_subscriptions(db_session, as_of=AS_OF)
    assert {s["merchant"] for s in stale} == {"chatgpt plus", "spotify"}

    candidates = {
        c["merchant"]: c["review_reasons"] for c in get_review_candidates(db_session, as_of=AS_OF)
    }
    assert "recent_price_increase" in candidates["disney+ hotstar"]
    assert "long_running" in candidates["chatgpt plus"]
    assert "high_annual_spend" in candidates["chatgpt plus"]

    details = get_subscription_details(db_session, name="Hotstar")
    assert details is not None
    assert details["merchant"] == "disney+ hotstar"
    assert len(details["price_history"]) == 1
    assert details["price_history"][0]["old_amount"] == "249.00"
    assert details["price_history"][0]["new_amount"] == "299.00"

    assert get_subscription_details(db_session, name="NonExistentApp") is None


@pytest.mark.parametrize(
    ("question", "tool_name", "tool_args", "answer_fn", "expected_substring"),
    [
        (
            "What active subscriptions do I have?",
            "list_active_subscriptions",
            {},
            lambda r: f"You have {len(r)} active subscriptions.",
            "3",
        ),
        (
            "List my active INR services.",
            "list_active_subscriptions",
            {},
            lambda r: "INR: " + ", ".join(s["display_name"] for s in r if s["currency"] == "INR"),
            "Disney+ Hotstar",
        ),
        (
            "What payments are due in the next 30 days?",
            "get_upcoming_payments",
            {"days": 30},
            lambda r: f"{len(r)} upcoming payments.",
            "2",
        ),
        (
            "Any payment due in the next 16 days?",
            "get_upcoming_payments",
            {"days": 16},
            lambda r: r[0]["display_name"] if r else "No matching data.",
            "Disney+ Hotstar",
        ),
        (
            "What is my monthly spend per currency?",
            "get_totals_per_currency",
            {},
            lambda r: "; ".join(f"{x['currency']} {x['monthly_recurring']}/mo" for x in r),
            "INR 218.67/mo",
        ),
        (
            "What is my yearly commitment in USD and INR?",
            "get_totals_per_currency",
            {},
            lambda r: "; ".join(f"{x['currency']} {x['yearly_recurring']}/yr" for x in r),
            "USD 240.00/yr",
        ),
        (
            "Which subscriptions look stale?",
            "find_stale_subscriptions",
            {},
            lambda r: ", ".join(s["display_name"] for s in r),
            "Spotify",
        ),
        (
            "Which subscriptions should I review?",
            "get_review_candidates",
            {},
            lambda r: ", ".join(s["display_name"] for s in r),
            "Disney+ Hotstar",
        ),
        (
            "Show me Hotstar's price history.",
            "get_subscription_details",
            {"name": "Hotstar"},
            lambda r: (
                f"Hotstar went from {r['price_history'][0]['old_amount']} "
                f"to {r['price_history'][0]['new_amount']} {r['currency']}."
            ),
            "299.00",
        ),
        (
            "Do I have a Hulu subscription?",
            "get_subscription_details",
            {"name": "Hulu"},
            lambda r: "No matching data for Hulu." if r is None else r["display_name"],
            "No matching data",
        ),
    ],
)
def test_ten_questions_grounded_via_chat_graph_and_endpoint(
    db_session: Session,
    question: str,
    tool_name: str,
    tool_args: dict[str, Any],
    answer_fn,
    expected_substring: str,
) -> None:
    _seed_dataset(db_session)
    model = ScriptedChatModel(tool_name, tool_args, answer_fn)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_chat_model] = lambda: model

    with TestClient(app) as client:
        resp = client.post("/chat", json={"question": question, "as_of": AS_OF.isoformat()})

    assert resp.status_code == 200
    body = resp.json()
    assert [tc["name"] for tc in body["tool_calls"]] == [tool_name]
    assert expected_substring in body["answer"]
    assert body["ungrounded_numbers"] == []


def test_detects_invented_number_not_in_tool_results(db_session: Session) -> None:
    _seed_dataset(db_session)
    hallucinating_model = ScriptedChatModel(
        "get_totals_per_currency",
        {},
        lambda _r: "Your monthly spend is INR 999.99 and USD 20.00.",
    )
    result = run_chat(
        session=db_session,
        question="What is my monthly spend?",
        model=hallucinating_model,
        as_of=AS_OF,
    )
    assert "999.99" in result.ungrounded_numbers
    assert "20.00" not in result.ungrounded_numbers
    assert find_ungrounded_numbers("Paid 100 INR", [{"amount": "100.00"}]) == []


def test_preserves_raw_content_for_gemini_thought_signatures(db_session: Session) -> None:
    _seed_dataset(db_session)
    sentinel_content = {"opaque": "thought_signature_bytes"}
    seen_messages: list[dict[str, Any]] = []

    class SignatureCheckingModel:
        def __init__(self) -> None:
            self.step = 0

        def invoke(
            self,
            *,
            system_prompt: str,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
        ) -> ModelTurn:
            if self.step == 0:
                self.step += 1
                return ModelTurn(
                    tool_calls=[{"name": "get_totals_per_currency", "args": {}}],
                    raw_content=sentinel_content,
                )
            seen_messages.extend(messages)
            return ModelTurn(text="Monthly INR 218.67")

    result = run_chat(
        session=db_session,
        question="Monthly spend?",
        model=SignatureCheckingModel(),
        as_of=AS_OF,
    )
    assert result.answer == "Monthly INR 218.67"
    assistant_turn = next(m for m in seen_messages if m["role"] == "assistant_tool_calls")
    assert assistant_turn["raw_content"] is sentinel_content


def test_chat_stream_emits_sse_events(db_session: Session) -> None:
    import json

    _seed_dataset(db_session)

    class StreamingFakeModel:
        def __init__(self) -> None:
            self.step = 0

        def invoke(self, **_: Any) -> ModelTurn:
            return ModelTurn(text="fallback")

        def stream_turn(self, **_: Any):
            if self.step == 0:
                self.step += 1
                yield ModelTurn(tool_calls=[{"name": "get_totals_per_currency", "args": {}}])
                return
            yield "Monthly INR "
            yield "218.67"

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_chat_model] = lambda: StreamingFakeModel()

    with (
        TestClient(app) as client,
        client.stream(
            "POST",
            "/chat/stream",
            json={"question": "Monthly spend?", "as_of": AS_OF.isoformat()},
        ) as resp,
    ):
        assert resp.status_code == 200
        events = [json.loads(line[6:]) for line in resp.iter_lines() if line.startswith("data: ")]

    types = [e["type"] for e in events]
    assert types == ["tool_call", "tool_result", "token", "token", "done"]
    assert events[-1]["answer"] == "Monthly INR 218.67"
    assert events[-1]["ungrounded_numbers"] == []
