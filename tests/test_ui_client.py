"""Unit tests for the Streamlit HTTP API client and strict UI isolation."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx

from reccur.ui.api_client import ReccurAPIClient

DASHBOARD_PATH = Path(__file__).resolve().parent.parent / "src" / "reccur" / "ui" / "dashboard.py"
CLIENT_PATH = Path(__file__).resolve().parent.parent / "src" / "reccur" / "ui" / "api_client.py"


def _make_client() -> tuple[ReccurAPIClient, list[tuple[str, str, dict | None]]]:
    recorded: list[tuple[str, str, dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        recorded.append((request.method, str(request.url), body))
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/scan":
            return httpx.Response(200, json={"scanned": 5, "persisted": 2})
        if request.url.path == "/subscriptions":
            return httpx.Response(200, json=[{"merchant": "spotify"}])
        if request.url.path == "/payments/upcoming":
            return httpx.Response(200, json=[{"merchant": "disney+ hotstar"}])
        if request.url.path == "/spend/summary":
            return httpx.Response(200, json={"currencies": []})
        if request.url.path == "/review":
            return httpx.Response(200, json=[{"id": 1, "resolved": False}])
        if request.url.path == "/review/1/approve":
            return httpx.Response(200, json={"resolved": True})
        if request.url.path == "/review/1/edit":
            return httpx.Response(200, json={"resolved": True, "items_persisted": 2})
        if request.url.path == "/review/1/drop":
            return httpx.Response(200, json={"resolved": True})
        if request.url.path == "/chat":
            return httpx.Response(
                200,
                json={
                    "answer": "1 active subscription",
                    "tool_calls": [],
                    "ungrounded_numbers": [],
                },
            )
        return httpx.Response(404, json={"detail": "not found"})

    client = ReccurAPIClient(
        base_url="http://test-api",
        transport=httpx.MockTransport(handler),
    )
    return client, recorded


def test_api_client_calls_expected_endpoints() -> None:
    client, recorded = _make_client()

    assert client.health() == {"status": "ok"}
    assert client.scan(split="train", limit=10, allow_live_calls=False)["persisted"] == 2
    assert client.list_subscriptions(status="active") == [{"merchant": "spotify"}]
    assert client.list_upcoming_payments(days=15, as_of="2026-06-01")[0]["merchant"] == (
        "disney+ hotstar"
    )
    assert client.get_spend_summary() == {"currencies": []}
    assert client.list_review_items(resolved=False)[0]["id"] == 1
    assert client.approve_review(1)["resolved"] is True
    assert client.edit_review(1, email_type="receipt", items=[{"merchant": "A"}])["resolved"]
    assert client.drop_review(1)["resolved"] is True
    assert client.chat("How much?", as_of="2026-06-01")["answer"] == "1 active subscription"

    assert len(recorded) == 10
    assert recorded[-1][0] == "POST"
    assert recorded[-1][1].endswith("/chat")


def test_dashboard_never_imports_backend_or_agent_directly() -> None:
    forbidden_prefixes = (
        "reccur.db",
        "reccur.services",
        "reccur.pipeline",
        "reccur.chat_agent",
        "reccur.chat_tools",
        "reccur.persistence",
        "reccur.extractor",
    )
    for path in (DASHBOARD_PATH, CLIENT_PATH):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for prefix in forbidden_prefixes:
                    assert not node.module.startswith(prefix), (
                        f"{path.name} must talk over HTTP, not import {node.module}"
                    )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    for prefix in forbidden_prefixes:
                        assert not alias.name.startswith(prefix), (
                            f"{path.name} must talk over HTTP, not import {alias.name}"
                        )
