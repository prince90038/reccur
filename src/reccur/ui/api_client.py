"""Thin HTTP client used by the Streamlit dashboard to talk to the FastAPI backend."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import httpx

DEFAULT_API_BASE_URL = "http://127.0.0.1:8000"


class ReccurAPIClient:
    """HTTP-only client wrapping Reccur FastAPI endpoints."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        resolved = base_url or os.getenv("RECCUR_API_URL", DEFAULT_API_BASE_URL)
        self.base_url = resolved.rstrip("/")
        self._timeout = timeout
        self._transport = transport

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        with httpx.Client(
            base_url=self.base_url,
            timeout=self._timeout,
            transport=self._transport,
        ) as client:
            response = client.request(method, path, params=params, json=json_body)
            response.raise_for_status()
            return response.json()

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def scan(
        self,
        *,
        split: str = "train",
        limit: int = 50,
        allow_live_calls: bool = False,
        reset_existing: bool = False,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/scan",
            json_body={
                "split": split,
                "limit": limit,
                "allow_live_calls": allow_live_calls,
                "reset_existing": reset_existing,
            },
        )

    def list_subscriptions(self, *, status: str | None = None) -> list[dict[str, Any]]:
        params = {"status": status} if status else None
        return self._request("GET", "/subscriptions", params=params)

    def list_upcoming_payments(
        self,
        *,
        days: int = 30,
        as_of: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"days": days}
        if as_of:
            params["as_of"] = as_of
        return self._request("GET", "/payments/upcoming", params=params)

    def get_spend_summary(self) -> dict[str, Any]:
        return self._request("GET", "/spend/summary")

    def list_review_items(self, *, resolved: bool | None = None) -> list[dict[str, Any]]:
        params = {"resolved": str(resolved).lower()} if resolved is not None else None
        return self._request("GET", "/review", params=params)

    def approve_review(self, review_id: int, *, resolved_by: str = "dashboard") -> dict[str, Any]:
        return self._request(
            "POST",
            f"/review/{review_id}/approve",
            json_body={"resolved_by": resolved_by},
        )

    def edit_review(
        self,
        review_id: int,
        *,
        email_type: str,
        items: list[dict[str, Any]],
        resolved_by: str = "dashboard",
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/review/{review_id}/edit",
            json_body={
                "email_type": email_type,
                "items": items,
                "resolved_by": resolved_by,
            },
        )

    def drop_review(self, review_id: int, *, resolved_by: str = "dashboard") -> dict[str, Any]:
        return self._request(
            "POST",
            f"/review/{review_id}/drop",
            json_body={"resolved_by": resolved_by},
        )

    def chat(self, question: str, *, as_of: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"question": question}
        if as_of:
            body["as_of"] = as_of
        return self._request("POST", "/chat", json_body=body)

    def stream_chat(
        self,
        question: str,
        *,
        as_of: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream SSE events (tool_call, tool_result, token, done, error) from /chat/stream."""
        body: dict[str, Any] = {"question": question}
        if as_of:
            body["as_of"] = as_of
        with (
            httpx.Client(
                base_url=self.base_url,
                timeout=self._timeout,
                transport=self._transport,
            ) as client,
            client.stream("POST", "/chat/stream", json=body) as response,
        ):
            response.raise_for_status()
            for line in response.iter_lines():
                if not line.startswith("data: "):
                    continue
                payload = line[6:].strip()
                if payload:
                    yield json.loads(payload)
