"""Unit and API tests for Phase 13 LangSmith tracing and guardrails (0 API calls)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from reccur.api import create_app
from reccur.api.deps import get_cache, get_chat_model, get_db, get_email_source_factory
from reccur.chat_agent import OUT_OF_SCOPE_RESPONSE, ModelTurn
from reccur.extractor import ExtractionCache
from reccur.guardrails import DailyCallBudget, SlidingWindowRateLimiter
from reccur.observability import configure_langsmith


class OffTopicFakeModel:
    """Simulates Gemini ignoring instructions and answering a coding question with no tools."""

    def invoke(self, **_: Any) -> ModelTurn:
        return ModelTurn(text="def add(a, b):\n    return a + b")

    def stream_turn(self, **_: Any):
        yield "def add(a, b):\n"
        yield "    return a + b"


def test_configure_langsmith_states(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "LANGSMITH_TRACING",
        "LANGCHAIN_TRACING_V2",
        "LANGSMITH_API_KEY",
        "LANGCHAIN_API_KEY",
        "LANGSMITH_PROJECT",
        "LANGCHAIN_PROJECT",
    ):
        monkeypatch.delenv(var, raising=False)

    assert configure_langsmith().reason == "tracing_flag_off"

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    assert configure_langsmith().reason == "missing_api_key"

    monkeypatch.setenv("LANGSMITH_API_KEY", "test-placeholder-not-real")
    monkeypatch.setenv("LANGSMITH_PROJECT", "reccur-test")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setenv("LANGCHAIN_PROJECT", "reccur-test")
    status = configure_langsmith()
    assert status.enabled is True
    assert status.project == "reccur-test"


def test_sliding_window_rate_limiter() -> None:
    limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=60.0)
    assert limiter.check("ip-1", now=0.0).allowed is True
    assert limiter.check("ip-1", now=10.0).allowed is True
    blocked = limiter.check("ip-1", now=20.0)
    assert blocked.allowed is False
    assert blocked.retry_after_seconds > 0

    # Different client is isolated.
    assert limiter.check("ip-2", now=20.0).allowed is True
    # Oldest hit expires after 60s window.
    assert limiter.check("ip-1", now=61.0).allowed is True


def test_daily_call_budget() -> None:
    budget = DailyCallBudget(max_calls_per_day=2)
    day1 = date(2026, 12, 20)
    day2 = date(2026, 12, 21)

    assert budget.try_consume(today=day1) is True
    assert budget.try_consume(today=day1) is True
    assert budget.try_consume(today=day1) is False
    assert budget.remaining(today=day1) == 0

    # Resets on the next UTC day.
    assert budget.remaining(today=day2) == 2
    assert budget.try_consume(today=day2) is True

    unlimited = DailyCallBudget(max_calls_per_day=0)
    assert unlimited.remaining(today=day1) is None
    assert unlimited.try_consume(100, today=day1) is True


def test_chat_and_stream_refuse_off_topic_answers_without_tool_calls() -> None:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[get_chat_model] = lambda: OffTopicFakeModel()

    with TestClient(app) as client:
        resp = client.post("/chat", json={"question": "Write python code to sum two numbers"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["answer"] == OUT_OF_SCOPE_RESPONSE
        assert body["tool_calls"] == []
        assert "def add" not in body["answer"]

        with client.stream(
            "POST",
            "/chat/stream",
            json={"question": "Write python code to sum two numbers"},
        ) as stream_resp:
            assert stream_resp.status_code == 200
            events = [
                json.loads(line[6:])
                for line in stream_resp.iter_lines()
                if line.startswith("data: ")
            ]

    tokens = "".join(e["text"] for e in events if e["type"] == "token")
    assert "def add" not in tokens
    assert events[-1]["type"] == "done"
    assert events[-1]["answer"] == OUT_OF_SCOPE_RESPONSE


def test_chat_and_scan_enforce_rate_limits_and_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("RATE_LIMIT_CHAT_PER_MIN", "1")
    monkeypatch.setenv("RATE_LIMIT_SCAN_PER_MIN", "1")
    monkeypatch.setenv("MAX_EMAILS_PER_SCAN", "5")
    monkeypatch.setenv("MAX_DAILY_LIVE_LLM_CALLS", "2")

    app = create_app()
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[get_chat_model] = lambda: OffTopicFakeModel()
    app.dependency_overrides[get_cache] = lambda: ExtractionCache(tmp_path / "cache.json")

    class EmptySource:
        def fetch_emails(self, *, limit: int | None = None):
            return []

    app.dependency_overrides[get_email_source_factory] = lambda: lambda _split: EmptySource()

    with TestClient(app) as client:
        first_chat = client.post("/chat", json={"question": "Hello"})
        assert first_chat.status_code == 200
        second_chat = client.post("/chat", json={"question": "Again"})
        assert second_chat.status_code == 429
        assert "Retry-After" in second_chat.headers

        over_limit_scan = client.post("/scan", json={"split": "train", "limit": 10})
        assert over_limit_scan.status_code == 422

        # Previous /scan already consumed the 1/min scan slot.
        second_scan = client.post("/scan", json={"split": "train", "limit": 1})
        assert second_scan.status_code == 429


def test_chat_enforces_daily_live_llm_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RATE_LIMIT_CHAT_PER_MIN", "20")
    monkeypatch.setenv("MAX_DAILY_LIVE_LLM_CALLS", "1")

    app = create_app()
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[get_chat_model] = lambda: OffTopicFakeModel()

    with TestClient(app) as client:
        assert client.post("/chat", json={"question": "One"}).status_code == 200
        blocked = client.post("/chat", json={"question": "Two"})
        assert blocked.status_code == 429
        assert "budget" in blocked.json()["detail"].lower()
