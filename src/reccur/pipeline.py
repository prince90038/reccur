"""LangGraph extraction pipeline with pre-filtering, validation, retries, and checkpointing."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from reccur.cleaning import FilterDecision, NormalizedEmail, normalize_email, prefilter
from reccur.email_source import RawEmail
from reccur.extractor import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    ExtractionCache,
    GeminiClient,
    LLMClient,
    get_configured_model,
)
from reccur.schemas import NO_ITEM_EMAIL_TYPES, EmailType, ExtractedItem, ExtractionResult

DEFAULT_MAX_RETRIES = 1
DEFAULT_CONFIDENCE_THRESHOLD = 0.75
MAX_FUTURE_EVENT_DAYS = 30


class PipelineState(TypedDict, total=False):
    """State carried across nodes for one email processed by the LangGraph pipeline."""

    email: RawEmail
    normalized: NormalizedEmail
    filter_decision: FilterDecision
    raw_extraction_json: str | None
    extraction: ExtractionResult | None
    validation_errors: list[str]
    retry_count: int
    max_retries: int
    confidence_threshold: float
    from_cache: bool
    latency_ms: float
    usage: dict[str, int] | None
    review_reason: str | None
    outcome: str
    trace: list[str]
    human_override: bool


def _append_trace(state: PipelineState, step: str) -> list[str]:
    return [*state.get("trace", []), step]


def _build_repair_text(clean_text: str, errors: list[str], previous_raw: str | None) -> str:
    bullet_errors = "\n".join(f"- {err}" for err in errors)
    parts = [
        clean_text,
        "\n---",
        "Your previous JSON output failed validation with these errors:",
        bullet_errors,
    ]
    if previous_raw:
        parts.append(f"Previous output:\n{previous_raw}")
    parts.append("Please return a corrected JSON object matching the schema and rules.")
    return "\n".join(parts)


def _plausibility_errors(result: ExtractionResult, email: RawEmail) -> list[str]:
    """Check domain plausibility rules beyond Pydantic field constraints."""
    errors: list[str] = []
    max_event_date = email.received_at.date() + timedelta(days=MAX_FUTURE_EVENT_DAYS)
    for idx, item in enumerate(result.items):
        if item.event_date is not None and item.event_date > max_event_date:
            errors.append(
                f"item[{idx}].event_date {item.event_date.isoformat()} is more than "
                f"{MAX_FUTURE_EVENT_DAYS} days after email date "
                f"{email.received_at.date().isoformat()}"
            )
    return errors


def build_pipeline(
    *,
    client: LLMClient | None = None,
    cache: ExtractionCache | None = None,
    model: str | None = None,
    prompt_version: str = PROMPT_VERSION,
    system_prompt: str = SYSTEM_PROMPT,
    temperature: float = 0.0,
    checkpointer: BaseCheckpointSaver | None = None,
    allow_live_calls: bool = True,
):
    """Build and compile the Phase 6 LangGraph pipeline."""
    resolved_model = model or get_configured_model()
    active_client = client

    def _get_client() -> LLMClient:
        nonlocal active_client
        if active_client is None:
            if not allow_live_calls:
                raise RuntimeError("Cache miss and live LLM calls are disabled.")
            active_client = GeminiClient()
        return active_client

    def normalize_and_redact_node(state: PipelineState) -> dict[str, Any]:
        normalized = normalize_email(state["email"])
        return {
            "normalized": normalized,
            "trace": _append_trace(state, "normalize_and_redact"),
        }

    def pre_filter_node(state: PipelineState) -> dict[str, Any]:
        decision = prefilter(state["normalized"])
        update: dict[str, Any] = {
            "filter_decision": decision,
            "trace": _append_trace(state, "pre_filter"),
        }
        if not decision.keep:
            update["outcome"] = "filtered_out"
            update["extraction"] = None
            update["validation_errors"] = []
        return update

    def classify_and_extract_node(state: PipelineState) -> dict[str, Any]:
        normalized = state["normalized"]
        prior_errors = state.get("validation_errors") or []
        is_retry = bool(prior_errors)
        retry_count = state.get("retry_count", 0) + (1 if is_retry else 0)

        if not is_retry and cache is not None:
            cached = cache.get(
                content_hash=normalized.content_hash,
                prompt_version=prompt_version,
                model=resolved_model,
            )
            if cached is not None:
                return {
                    "raw_extraction_json": None,
                    "extraction": ExtractionResult.model_validate(cached["result"]),
                    "from_cache": True,
                    "latency_ms": 0.0,
                    "usage": cached.get("usage"),
                    "retry_count": retry_count,
                    "trace": _append_trace(state, "classify_and_extract:cache"),
                }

        prompt_input = (
            _build_repair_text(
                normalized.clean_text,
                prior_errors,
                state.get("raw_extraction_json"),
            )
            if is_retry
            else normalized.clean_text
        )

        llm = _get_client()
        started = time.perf_counter()
        raw_json, usage = llm.generate_json(
            email_text=prompt_input,
            system_prompt=system_prompt,
            model=resolved_model,
            temperature=temperature,
            json_schema=ExtractionResult.model_json_schema(),
        )
        latency_ms = (time.perf_counter() - started) * 1000.0
        return {
            "raw_extraction_json": raw_json,
            "extraction": None,
            "from_cache": False,
            "latency_ms": latency_ms,
            "usage": usage,
            "retry_count": retry_count,
            "trace": _append_trace(
                state,
                f"classify_and_extract:{'retry' if is_retry else 'live'}",
            ),
        }

    def validate_node(state: PipelineState) -> dict[str, Any]:
        raw_json = state.get("raw_extraction_json")
        existing = state.get("extraction")
        errors: list[str] = []
        parsed: ExtractionResult | None = existing

        if raw_json is not None:
            try:
                parsed = ExtractionResult.model_validate_json(raw_json)
            except ValidationError as exc:
                parsed = None
                errors = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
        elif parsed is None:
            errors = ["missing extraction output"]

        if parsed is not None and not errors:
            errors = _plausibility_errors(parsed, state["email"])

        review_reason: str | None = None
        if errors:
            if state.get("retry_count", 0) >= state.get("max_retries", DEFAULT_MAX_RETRIES):
                review_reason = "validation_failed"
        elif parsed is not None and parsed.email_type not in NO_ITEM_EMAIL_TYPES:
            if parsed.is_multi_item:
                review_reason = "multi_item_receipt"
            elif any(
                item.confidence < state.get("confidence_threshold", DEFAULT_CONFIDENCE_THRESHOLD)
                for item in parsed.items
            ):
                review_reason = "low_confidence"

            # Cache only valid extractions (skip human overrides).
            if (
                not state.get("from_cache")
                and not state.get("human_override")
                and cache is not None
                and "normalized" in state
            ):
                cache.set(
                    content_hash=state["normalized"].content_hash,
                    prompt_version=prompt_version,
                    model=resolved_model,
                    result=parsed,
                    usage=state.get("usage"),
                )
        elif (
            parsed is not None
            and not errors
            and not state.get("from_cache")
            and not state.get("human_override")
            and cache is not None
            and "normalized" in state
        ):
            cache.set(
                content_hash=state["normalized"].content_hash,
                prompt_version=prompt_version,
                model=resolved_model,
                result=parsed,
                usage=state.get("usage"),
            )

        return {
            "extraction": parsed,
            "validation_errors": errors,
            "review_reason": review_reason,
            "trace": _append_trace(state, "validate"),
        }

    def route_to_review_node(state: PipelineState) -> dict[str, Any]:
        return {
            "outcome": "review_queue",
            "trace": _append_trace(state, "route_to_review"),
        }

    def finalize_node(state: PipelineState) -> dict[str, Any]:
        extraction = state.get("extraction")
        outcome = (
            "non_subscription"
            if extraction is not None and extraction.email_type in NO_ITEM_EMAIL_TYPES
            else "ready"
        )
        return {
            "outcome": outcome,
            "trace": _append_trace(state, "finalize"),
        }

    def route_after_prefilter(
        state: PipelineState,
    ) -> Literal["classify_and_extract", "__end__"]:
        if not state["filter_decision"].keep:
            return END
        return "classify_and_extract"

    def route_after_validate(
        state: PipelineState,
    ) -> Literal["classify_and_extract", "route_to_review", "finalize"]:
        if state.get("validation_errors"):
            if state.get("retry_count", 0) < state.get("max_retries", DEFAULT_MAX_RETRIES):
                return "classify_and_extract"
            return "route_to_review"
        if state.get("review_reason") is not None:
            return "route_to_review"
        return "finalize"

    builder = StateGraph(PipelineState)
    builder.add_node("normalize_and_redact", normalize_and_redact_node)
    builder.add_node("pre_filter", pre_filter_node)
    builder.add_node("classify_and_extract", classify_and_extract_node)
    builder.add_node("validate", validate_node)
    builder.add_node("route_to_review", route_to_review_node)
    builder.add_node("finalize", finalize_node)

    builder.add_edge(START, "normalize_and_redact")
    builder.add_edge("normalize_and_redact", "pre_filter")
    builder.add_conditional_edges(
        "pre_filter",
        route_after_prefilter,
        {"classify_and_extract": "classify_and_extract", END: END},
    )
    builder.add_edge("classify_and_extract", "validate")
    builder.add_conditional_edges(
        "validate",
        route_after_validate,
        {
            "classify_and_extract": "classify_and_extract",
            "route_to_review": "route_to_review",
            "finalize": "finalize",
        },
    )
    builder.add_edge("route_to_review", END)
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer or MemorySaver())


def run_email(
    graph: Any,
    email: RawEmail,
    *,
    thread_id: str | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> PipelineState:
    """Invoke the compiled LangGraph pipeline for a single email with checkpointing."""
    config = {"configurable": {"thread_id": thread_id or email.email_id}}
    initial_state: PipelineState = {
        "email": email,
        "validation_errors": [],
        "retry_count": 0,
        "max_retries": max_retries,
        "confidence_threshold": confidence_threshold,
        "from_cache": False,
        "latency_ms": 0.0,
        "usage": None,
        "review_reason": None,
        "trace": [],
        "human_override": False,
    }
    return graph.invoke(initial_state, config=config)


def revalidate_item(
    *,
    email_id: str,
    email_type: EmailType,
    item: ExtractedItem,
    received_date: datetime | None = None,
    graph: Any | None = None,
) -> PipelineState:
    """Re-enter the LangGraph pipeline at the validate node with a human-corrected item.

    Sets confidence to 1.0, marks human_override=True, and never calls the LLM.
    """
    active_graph = graph or build_pipeline(allow_live_calls=False)
    corrected = item.model_copy(update={"confidence": 1.0})
    extraction = ExtractionResult(email_type=email_type, items=[corrected])
    email_dt = received_date or datetime.now(UTC)
    synthetic_email = RawEmail(
        email_id=email_id,
        sender="human-review@local",
        subject="Human review resolution",
        body="Corrected via review queue.",
        received_at=email_dt,
    )
    config = {"configurable": {"thread_id": f"review:{email_id}:{id(corrected)}"}}
    active_graph.update_state(
        config,
        {
            "email": synthetic_email,
            "extraction": extraction,
            "raw_extraction_json": None,
            "validation_errors": [],
            "retry_count": 0,
            "max_retries": 0,
            "confidence_threshold": 0.0,
            "from_cache": False,
            "latency_ms": 0.0,
            "usage": None,
            "review_reason": None,
            "trace": [],
            "human_override": True,
        },
        as_node="classify_and_extract",
    )
    return active_graph.invoke(None, config=config)
