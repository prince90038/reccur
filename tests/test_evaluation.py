"""Unit tests for Phase 8 baselines, metrics, and Markdown report generation (0 API calls)."""

from datetime import UTC, date, datetime
from decimal import Decimal

from reccur.baselines import ZERO_SHOT_PROMPT_VERSION, regex_extract
from reccur.email_source import GroundTruthItem, GroundTruthRecord, RawEmail
from reccur.evaluation import (
    EmailPrediction,
    compute_metrics,
    estimate_cost_usd,
    render_markdown_report,
)
from reccur.schemas import EmailType, ExtractedItem, ExtractionResult, Frequency


def _email(subject: str, body: str, sender: str = "billing@hotstar.com") -> RawEmail:
    return RawEmail(
        email_id="eval_1",
        sender=sender,
        subject=subject,
        body=body,
        received_at=datetime(2026, 5, 1, tzinfo=UTC),
    )


def test_zero_shot_uses_distinct_prompt_version() -> None:
    assert ZERO_SHOT_PROMPT_VERSION == "baseline_zero_shot_v1"


def test_regex_baseline_extracts_receipt_and_drops_otp() -> None:
    rcpt = regex_extract(
        _email(
            "Your Disney+ Hotstar payment receipt",
            "Amount charged: Rs. 299.00 (INR). Billing frequency: quarterly. 2026-05-01 2026-07-30",
        )
    )
    assert rcpt.email_type == EmailType.RECEIPT
    assert rcpt.items[0].merchant == "Disney+ Hotstar"
    assert rcpt.items[0].amount == Decimal("299.00")
    assert rcpt.items[0].currency == "INR"
    assert rcpt.items[0].frequency == Frequency.QUARTERLY

    otp = regex_extract(_email("Your One Time Password (OTP)", "Use OTP 123456."))
    assert otp.email_type == EmailType.OTHER
    assert otp.items == []


def test_compute_metrics_calculates_detection_fields_and_retry_rate() -> None:
    labels = [
        GroundTruthRecord(
            email_id="e1",
            email_type=EmailType.RECEIPT,
            expected_items=[
                GroundTruthItem(
                    merchant="Disney+ Hotstar",
                    plan_name="Super",
                    account_hint="HDFC-4821",
                    amount=Decimal("299.00"),
                    currency="INR",
                    frequency=Frequency.QUARTERLY,
                    event_date=date(2026, 5, 1),
                    next_renewal_date=date(2026, 7, 30),
                )
            ],
        ),
        GroundTruthRecord(email_id="e2", email_type=EmailType.PROMO, expected_items=[]),
        GroundTruthRecord(
            email_id="e3",
            email_type=EmailType.REFUND,
            expected_items=[
                GroundTruthItem(
                    merchant="Netflix",
                    plan_name="Standard",
                    account_hint=None,
                    amount=Decimal("499.00"),
                    currency="INR",
                    frequency=Frequency.MONTHLY,
                    event_date=date(2026, 5, 2),
                    next_renewal_date=None,
                )
            ],
        ),
    ]
    preds = [
        EmailPrediction(
            email_id="e1",
            result=ExtractionResult(
                email_type=EmailType.RECEIPT,
                items=[
                    ExtractedItem(
                        merchant="Hotstar",
                        plan_name="Super",
                        account_hint="hdfc-4821",
                        amount=Decimal("299.00"),
                        currency="INR",
                        frequency=Frequency.QUARTERLY,
                        event_date=date(2026, 5, 1),
                        next_renewal_date=date(2026, 7, 30),
                        confidence=0.95,
                    )
                ],
            ),
            latency_ms=800.0,
            usage={"prompt_tokens": 1000, "output_tokens": 100},
            had_retry=True,
            retry_recovered=True,
        ),
        EmailPrediction(
            email_id="e2",
            result=ExtractionResult(email_type=EmailType.PROMO, items=[]),
            latency_ms=500.0,
        ),
        EmailPrediction(
            email_id="e3",
            result=None,
            latency_ms=900.0,
            had_retry=True,
            retry_recovered=False,
            validation_failed=True,
        ),
    ]

    summary = compute_metrics(system="test", split="train", labels=labels, predictions=preds)
    assert summary.tp == 1
    assert summary.fp == 0
    assert summary.fn == 1
    assert summary.tn == 1
    assert summary.precision == 1.0
    assert summary.recall == 0.5
    assert summary.field_accuracy["merchant"] == 1.0
    assert summary.subscription_accuracy == 2 / 3
    assert summary.retry_recovery_rate == 0.5
    assert summary.validation_failures == 1
    assert estimate_cost_usd({"prompt_tokens": 1_000_000, "output_tokens": 0}) == 0.30

    md = render_markdown_report("Test Report", [summary], ["Sample note"])
    assert "## Summary Comparison" in md
    assert "Sample note" in md
    assert "50.0%" in md
