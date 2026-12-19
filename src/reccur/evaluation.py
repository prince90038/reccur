"""Evaluation metrics, cost estimation, and Markdown report generation for Phase 8."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from reccur.email_source import GroundTruthItem, GroundTruthRecord
from reccur.persistence import normalize_merchant
from reccur.schemas import NO_ITEM_EMAIL_TYPES, EmailType, ExtractedItem, ExtractionResult

# Reference paid-tier pricing for gemini-2.5-flash (USD per 1M tokens).
# Free-tier actual cost is $0.00; this estimates production cost equivalent.
INPUT_USD_PER_1M = 0.30
OUTPUT_USD_PER_1M = 2.50

TRACKED_FIELDS = (
    "merchant",
    "amount",
    "currency",
    "frequency",
    "event_date",
    "next_renewal_date",
)


@dataclass(frozen=True)
class EmailPrediction:
    """Prediction and telemetry recorded for a single evaluated email."""

    email_id: str
    result: ExtractionResult | None
    latency_ms: float = 0.0
    usage: dict[str, int] | None = None
    had_retry: bool = False
    retry_recovered: bool = False
    validation_failed: bool = False
    from_cache: bool = False


@dataclass
class PerTypeStats:
    total: int = 0
    type_correct: int = 0
    subscription_exact: int = 0
    validation_failures: int = 0


@dataclass
class EvalSummary:
    """Aggregated evaluation metrics for one system on one split."""

    system: str
    split: str
    total: int
    tp: int
    fp: int
    fn: int
    tn: int
    precision: float
    recall: float
    f1: float
    email_type_accuracy: float
    subscription_accuracy: float
    field_accuracy: dict[str, float]
    avg_latency_ms: float
    est_cost_per_email_usd: float
    retries_triggered: int
    retries_recovered: int
    retry_recovery_rate: float | None
    validation_failures: int
    cache_hits: int
    per_type: dict[str, PerTypeStats] = field(default_factory=dict)


def estimate_cost_usd(usage: dict[str, int] | None) -> float:
    """Estimate paid-tier USD cost for a single call from token usage."""
    if not usage:
        return 0.0
    prompt_tokens = usage.get("prompt_tokens", 0)
    output_tokens = usage.get("output_tokens", 0)
    return (prompt_tokens * INPUT_USD_PER_1M + output_tokens * OUTPUT_USD_PER_1M) / 1_000_000.0


def _sub_key(
    item: GroundTruthItem | ExtractedItem,
) -> tuple[str, str | None, str | None, str | None]:
    return (
        normalize_merchant(item.merchant),
        item.currency.upper() if item.currency else None,
        item.plan_name.strip().lower() if item.plan_name else None,
        item.account_hint.strip().upper() if item.account_hint else None,
    )


def _field_matches(field_name: str, got: ExtractedItem, exp: GroundTruthItem) -> bool:
    if field_name == "merchant":
        return normalize_merchant(got.merchant) == normalize_merchant(exp.merchant)
    if field_name == "amount":
        return got.amount == exp.amount
    if field_name == "currency":
        return (got.currency or None) == (exp.currency or None)
    if field_name == "frequency":
        return got.frequency == exp.frequency
    if field_name == "event_date":
        return got.event_date == exp.event_date
    if field_name == "next_renewal_date":
        return got.next_renewal_date == exp.next_renewal_date
    raise ValueError(f"Unknown field: {field_name}")


def _ratio(num: int, den: int) -> float:
    return num / den if den > 0 else 0.0


def compute_metrics(
    *,
    system: str,
    split: str,
    labels: list[GroundTruthRecord],
    predictions: list[EmailPrediction],
) -> EvalSummary:
    """Compute detection, field-level, subscription-level, cost, latency, and retry metrics."""
    label_map = {lbl.email_id: lbl for lbl in labels}
    tp = fp = fn = tn = 0
    type_correct = 0
    sub_exact = 0
    field_hits = {name: 0 for name in TRACKED_FIELDS}
    field_totals = {name: 0 for name in TRACKED_FIELDS}
    per_type: dict[str, PerTypeStats] = defaultdict(PerTypeStats)

    total_latency = 0.0
    total_cost = 0.0
    retries_triggered = 0
    retries_recovered = 0
    validation_failures = 0
    cache_hits = 0

    for pred in predictions:
        lbl = label_map[pred.email_id]
        stats = per_type[lbl.email_type.value]
        stats.total += 1
        total_latency += pred.latency_ms
        total_cost += estimate_cost_usd(pred.usage)
        if pred.from_cache:
            cache_hits += 1
        if pred.had_retry:
            retries_triggered += 1
            if pred.retry_recovered:
                retries_recovered += 1
        if pred.validation_failed:
            validation_failures += 1
            stats.validation_failures += 1

        gold_is_pos = lbl.email_type not in NO_ITEM_EMAIL_TYPES
        pred_type = pred.result.email_type if pred.result is not None else EmailType.OTHER
        pred_is_pos = pred.result is not None and pred_type not in NO_ITEM_EMAIL_TYPES

        if gold_is_pos and pred_is_pos:
            tp += 1
        elif not gold_is_pos and pred_is_pos:
            fp += 1
        elif gold_is_pos and not pred_is_pos:
            fn += 1
        else:
            tn += 1

        if pred.result is not None and pred.result.email_type == lbl.email_type:
            type_correct += 1
            stats.type_correct += 1

        if pred.result is not None:
            gold_keys = sorted(_sub_key(item) for item in lbl.expected_items)
            pred_keys = sorted(_sub_key(item) for item in pred.result.items)
            if gold_keys == pred_keys:
                sub_exact += 1
                stats.subscription_exact += 1

            if gold_is_pos and pred_is_pos:
                for idx, exp_item in enumerate(lbl.expected_items):
                    for name in TRACKED_FIELDS:
                        field_totals[name] += 1
                        if idx < len(pred.result.items) and _field_matches(
                            name, pred.result.items[idx], exp_item
                        ):
                            field_hits[name] += 1
        elif not gold_is_pos:
            pass

    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    f1 = _ratio(2 * tp, 2 * tp + fp + fn)
    total = len(predictions)
    retry_rate = (retries_recovered / retries_triggered) if retries_triggered > 0 else None

    return EvalSummary(
        system=system,
        split=split,
        total=total,
        tp=tp,
        fp=fp,
        fn=fn,
        tn=tn,
        precision=precision,
        recall=recall,
        f1=f1,
        email_type_accuracy=_ratio(type_correct, total),
        subscription_accuracy=_ratio(sub_exact, total),
        field_accuracy={
            name: _ratio(field_hits[name], field_totals[name]) for name in TRACKED_FIELDS
        },
        avg_latency_ms=_ratio(total_latency, total) if total > 0 else 0.0,
        est_cost_per_email_usd=_ratio(total_cost, total) if total > 0 else 0.0,
        retries_triggered=retries_triggered,
        retries_recovered=retries_recovered,
        retry_recovery_rate=retry_rate,
        validation_failures=validation_failures,
        cache_hits=cache_hits,
        per_type=dict(sorted(per_type.items())),
    )


def _fmt_pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def render_markdown_report(title: str, summaries: list[EvalSummary], notes: list[str]) -> str:
    """Render evaluation summaries into a clean Markdown report."""
    lines = [
        f"# {title}",
        "",
        "## Summary Comparison",
        "",
        (
            "| System | Split | N | Precision | Recall | F1 | Type Acc | Sub Acc "
            "| Avg Latency | Est. Cost/Email | Val Fails | Retry Recovery |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for s in summaries:
        retry_str = "N/A" if s.retry_recovery_rate is None else _fmt_pct(s.retry_recovery_rate)
        lines.append(
            f"| {s.system} | {s.split} | {s.total} | {_fmt_pct(s.precision)} "
            f"| {_fmt_pct(s.recall)} | {_fmt_pct(s.f1)} | {_fmt_pct(s.email_type_accuracy)} "
            f"| {_fmt_pct(s.subscription_accuracy)} | {s.avg_latency_ms:.0f}ms "
            f"| ${s.est_cost_per_email_usd:.5f} | {s.validation_failures} | {retry_str} |"
        )

    lines.extend(["", "## Field-Level Accuracy (on true positives)", ""])
    field_header = "| System | Split | " + " | ".join(TRACKED_FIELDS) + " |"
    field_sep = "| --- | --- | " + " | ".join("---" for _ in TRACKED_FIELDS) + " |"
    lines.extend([field_header, field_sep])
    for s in summaries:
        vals = " | ".join(_fmt_pct(s.field_accuracy[f]) for f in TRACKED_FIELDS)
        lines.append(f"| {s.system} | {s.split} | {vals} |")

    for s in summaries:
        lines.extend(
            [
                "",
                f"## Breakdown by Email Type: `{s.system}` (`{s.split}`, n={s.total})",
                "",
                "| Email Type | Total | Type Acc | Sub Exact | Val Fails |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for etype, stats in s.per_type.items():
            type_pct = _fmt_pct(_ratio(stats.type_correct, stats.total))
            sub_pct = _fmt_pct(_ratio(stats.subscription_exact, stats.total))
            lines.append(
                f"| `{etype}` | {stats.total} | {type_pct} | {sub_pct} "
                f"| {stats.validation_failures} |"
            )

    if notes:
        lines.extend(["", "## Notes", ""])
        for note in notes:
            lines.append(f"- {note}")

    lines.append("")
    return "\n".join(lines)
