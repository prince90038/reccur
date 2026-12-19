"""Unit tests for the Phase 6 LangGraph pipeline (mocked LLM, 0 API calls)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reccur.email_source import FileEmailSource, GroundTruthRecord, RawEmail
from reccur.extractor import ExtractionCache
from reccur.pipeline import build_pipeline, run_email
from reccur.schemas import EmailType

REPO_ROOT = Path(__file__).resolve().parent.parent
TRAIN_DIR = REPO_ROOT / "data" / "train"


class SequenceFakeClient:
    """Fake LLM returning scripted responses and capturing prompts."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.prompts: list[str] = []

    def generate_json(
        self,
        *,
        email_text: str,
        system_prompt: str,
        model: str,
        temperature: float,
        json_schema: dict[str, Any],
    ) -> tuple[str, dict[str, int] | None]:
        self.prompts.append(email_text)
        return self._responses.pop(0), {
            "prompt_tokens": 50,
            "output_tokens": 25,
            "total_tokens": 75,
        }


def _make_email(**overrides: object) -> RawEmail:
    base: dict[str, Any] = {
        "email_id": "p6_001",
        "sender": "billing@hotstar.com",
        "subject": "Your Disney+ Hotstar receipt",
        "body": "Amount charged: Rs. 299.00 (INR). Billing frequency: quarterly.",
        "received_at": datetime(2026, 5, 1, tzinfo=UTC),
    }
    base.update(overrides)
    return RawEmail(**base)


def _receipt_json(
    *,
    merchant: str = "Disney+ Hotstar",
    amount: str = "299.00",
    confidence: float = 0.95,
    event_date: str | None = "2026-05-01",
) -> str:
    return json.dumps(
        {
            "email_type": "receipt",
            "items": [
                {
                    "merchant": merchant,
                    "plan_name": "Super",
                    "account_hint": "HDFC-4821",
                    "amount": amount,
                    "currency": "INR",
                    "frequency": "quarterly",
                    "event_date": event_date,
                    "next_renewal_date": "2026-07-30",
                    "confidence": confidence,
                }
            ],
        }
    )


def _label_to_json(label: GroundTruthRecord) -> str:
    items = [
        {
            "merchant": item.merchant,
            "plan_name": item.plan_name,
            "account_hint": item.account_hint,
            "amount": str(item.amount) if item.amount is not None else None,
            "currency": item.currency,
            "frequency": item.frequency.value,
            "event_date": item.event_date.isoformat() if item.event_date else None,
            "next_renewal_date": (
                item.next_renewal_date.isoformat() if item.next_renewal_date else None
            ),
            "confidence": 0.95,
        }
        for item in label.expected_items
    ]
    return json.dumps({"email_type": label.email_type.value, "items": items})


def test_graph_diagram_renders_mermaid() -> None:
    graph = build_pipeline(client=SequenceFakeClient([]))
    mermaid = graph.get_graph().draw_mermaid()
    assert "normalize_and_redact" in mermaid
    assert "pre_filter" in mermaid
    assert "classify_and_extract" in mermaid
    assert "validate" in mermaid
    assert "route_to_review" in mermaid
    assert "finalize" in mermaid


def test_prefilter_exits_early_without_calling_llm() -> None:
    client = SequenceFakeClient([])
    graph = build_pipeline(client=client)
    otp_email = _make_email(
        email_id="otp_1",
        sender="noreply@hdfcbank.net",
        subject="Your One Time Password (OTP)",
        body="Use OTP 528779 to authorize your login.",
    )
    state = run_email(graph, otp_email)
    assert state["outcome"] == "filtered_out"
    assert state["trace"] == ["normalize_and_redact", "pre_filter"]
    assert client.prompts == []


def test_validate_retry_recovers_and_caches_valid_result(tmp_path: Path) -> None:
    invalid_promo = json.dumps(
        {
            "email_type": "promo",
            "items": [
                {
                    "merchant": "Disney+ Hotstar",
                    "amount": "299.00",
                    "currency": "INR",
                    "confidence": 0.9,
                }
            ],
        }
    )
    client = SequenceFakeClient([invalid_promo, _receipt_json()])
    cache = ExtractionCache(tmp_path / "cache.json")
    graph = build_pipeline(client=client, cache=cache)

    state = run_email(graph, _make_email(email_id="retry_ok"))
    assert state["outcome"] == "ready"
    assert state["retry_count"] == 1
    assert state["validation_errors"] == []
    assert state["trace"] == [
        "normalize_and_redact",
        "pre_filter",
        "classify_and_extract:live",
        "validate",
        "classify_and_extract:retry",
        "validate",
        "finalize",
    ]
    assert len(client.prompts) == 2
    assert "failed validation" in client.prompts[1]
    assert "promo emails must not contain any items" in client.prompts[1]

    # Checkpointer stored the final state under thread_id="retry_ok".
    snapshot = graph.get_state({"configurable": {"thread_id": "retry_ok"}})
    assert snapshot.values["outcome"] == "ready"
    assert snapshot.values["retry_count"] == 1


def test_retry_exhausted_routes_to_review_queue() -> None:
    bad_json = json.dumps({"email_type": "receipt", "items": []})
    client = SequenceFakeClient([bad_json, bad_json])
    graph = build_pipeline(client=client)

    state = run_email(graph, _make_email(email_id="retry_fail"), max_retries=1)
    assert state["outcome"] == "review_queue"
    assert state["review_reason"] == "validation_failed"
    assert state["retry_count"] == 1
    assert len(state["validation_errors"]) == 1


def test_multi_item_and_low_confidence_route_to_review_queue() -> None:
    multi_json = json.dumps(
        {
            "email_type": "receipt",
            "items": [
                {
                    "merchant": "Apple iCloud+",
                    "amount": "75.00",
                    "currency": "INR",
                    "confidence": 0.95,
                },
                {
                    "merchant": "Apple Music",
                    "amount": "99.00",
                    "currency": "INR",
                    "confidence": 0.95,
                },
            ],
        }
    )
    graph = build_pipeline(client=SequenceFakeClient([multi_json]))
    multi_state = run_email(graph, _make_email(email_id="multi_1"))
    assert multi_state["outcome"] == "review_queue"
    assert multi_state["review_reason"] == "multi_item_receipt"

    low_conf_graph = build_pipeline(client=SequenceFakeClient([_receipt_json(confidence=0.45)]))
    low_state = run_email(low_conf_graph, _make_email(email_id="low_1"))
    assert low_state["outcome"] == "review_queue"
    assert low_state["review_reason"] == "low_confidence"


def test_plausibility_check_flags_far_future_event_date() -> None:
    far_future = _receipt_json(event_date="2027-05-01")
    fixed = _receipt_json(event_date="2026-05-01")
    client = SequenceFakeClient([far_future, fixed])
    graph = build_pipeline(client=client)

    state = run_email(graph, _make_email(email_id="future_1"))
    assert state["outcome"] == "ready"
    assert state["retry_count"] == 1
    assert "more than 30 days after email date" in client.prompts[1]


def test_100_training_emails_run_end_to_end() -> None:
    source = FileEmailSource(TRAIN_DIR)
    emails = source.fetch_emails(limit=100)
    labels = {lbl.email_id: lbl for lbl in source.load_labels()}

    outcomes: dict[str, int] = {}
    for email in emails:
        lbl = labels[email.email_id]
        graph = build_pipeline(client=SequenceFakeClient([_label_to_json(lbl)]))
        state = run_email(graph, email)
        outcomes[state["outcome"]] = outcomes.get(state["outcome"], 0) + 1
        if lbl.email_type in {EmailType.PROMO, EmailType.OTHER}:
            assert state["outcome"] in {"filtered_out", "non_subscription"}
        elif "multi_item" in lbl.tags:
            assert state["outcome"] == "review_queue"
            assert state["review_reason"] == "multi_item_receipt"
        else:
            assert state["outcome"] == "ready"

    assert sum(outcomes.values()) == 100
    assert outcomes["filtered_out"] > 0
    assert outcomes["ready"] > 0
    assert outcomes["review_queue"] > 0
