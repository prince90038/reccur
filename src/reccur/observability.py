"""Optional LangSmith tracing setup (safe no-op when unconfigured)."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

DEFAULT_LANGSMITH_PROJECT = "reccur"


@dataclass(frozen=True)
class TracingStatus:
    """Snapshot of LangSmith tracing activation."""

    enabled: bool
    project: str
    reason: str


def _is_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def configure_langsmith() -> TracingStatus:
    """Enable LangSmith tracing only when both tracing flag and API key are configured.

    Never raises and never logs or exposes API key values.
    """
    load_dotenv()
    project = (
        os.getenv("LANGSMITH_PROJECT")
        or os.getenv("LANGCHAIN_PROJECT")
        or DEFAULT_LANGSMITH_PROJECT
    ).strip() or DEFAULT_LANGSMITH_PROJECT

    flag_on = _is_truthy(os.getenv("LANGSMITH_TRACING")) or _is_truthy(
        os.getenv("LANGCHAIN_TRACING_V2")
    )
    has_key = bool(os.getenv("LANGSMITH_API_KEY") or os.getenv("LANGCHAIN_API_KEY"))

    if not flag_on:
        return TracingStatus(enabled=False, project=project, reason="tracing_flag_off")
    if not has_key:
        return TracingStatus(enabled=False, project=project, reason="missing_api_key")

    # Sync both v2 (LangChain) and LangSmith env vars so LangGraph traces automatically.
    os.environ.setdefault("LANGSMITH_TRACING", "true")
    os.environ.setdefault("LANGCHAIN_TRACING_V2", "true")
    os.environ.setdefault("LANGSMITH_PROJECT", project)
    os.environ.setdefault("LANGCHAIN_PROJECT", project)
    return TracingStatus(enabled=True, project=project, reason="enabled")
