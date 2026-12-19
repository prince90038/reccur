"""Run Phase 8 evaluation comparing regex, Gemini zero-shot, and the LangGraph pipeline.

Protects the frozen test split (--confirm-frozen-test required) and protects free-tier
Gemini quota (--only-cached or --max-live-calls N --delay 6.5).

Examples:
    uv run python scripts/run_eval.py --split train --system regex
    uv run python scripts/run_eval.py --split train --system all --only-cached
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from reccur.baselines import (
    ZERO_SHOT_PROMPT_VERSION,
    regex_extract,
    zero_shot_extract,
)
from reccur.cleaning import normalize_email, prefilter
from reccur.email_source import FileEmailSource, GroundTruthRecord, RawEmail
from reccur.evaluation import (
    EmailPrediction,
    EvalSummary,
    compute_metrics,
    render_markdown_report,
)
from reccur.extractor import (
    DEFAULT_CACHE_PATH,
    PROMPT_VERSION,
    ExtractionCache,
    get_configured_model,
)
from reccur.pipeline import build_pipeline, run_email
from reccur.schemas import EmailType, ExtractionResult


def _run_regex(split: str, emails: list[RawEmail], labels: list[GroundTruthRecord]) -> EvalSummary:
    preds: list[EmailPrediction] = []
    for email in emails:
        started = time.perf_counter()
        result = regex_extract(email)
        latency_ms = (time.perf_counter() - started) * 1000.0
        preds.append(EmailPrediction(email_id=email.email_id, result=result, latency_ms=latency_ms))
    return compute_metrics(system="regex_baseline", split=split, labels=labels, predictions=preds)


def _run_zero_shot(
    split: str,
    emails: list[RawEmail],
    labels: list[GroundTruthRecord],
    *,
    cache: ExtractionCache,
    model: str,
    only_cached: bool,
    max_live_calls: int,
    delay: float,
    restrict_ids: set[str] | None = None,
) -> tuple[EvalSummary, int]:
    preds: list[EmailPrediction] = []
    eval_labels: list[GroundTruthRecord] = []
    label_map = {lbl.email_id: lbl for lbl in labels}
    live_calls = 0

    for email in emails:
        if restrict_ids is not None and email.email_id not in restrict_ids:
            continue
        normalized = normalize_email(email)
        is_cached = (
            cache.get(
                content_hash=normalized.content_hash,
                prompt_version=ZERO_SHOT_PROMPT_VERSION,
                model=model,
            )
            is not None
        )
        if not is_cached and (only_cached or live_calls >= max_live_calls):
            continue
        if not is_cached and live_calls > 0 and delay > 0:
            time.sleep(delay)

        result, from_cache, latency_ms, usage, val_failed = zero_shot_extract(
            email, cache=cache, model=model
        )
        if not from_cache:
            live_calls += 1
        preds.append(
            EmailPrediction(
                email_id=email.email_id,
                result=result,
                latency_ms=latency_ms,
                usage=usage,
                validation_failed=val_failed,
                from_cache=from_cache,
            )
        )
        eval_labels.append(label_map[email.email_id])

    summary = compute_metrics(
        system=f"zero_shot ({ZERO_SHOT_PROMPT_VERSION})",
        split=split,
        labels=eval_labels,
        predictions=preds,
    )
    return summary, live_calls


def _run_pipeline(
    split: str,
    emails: list[RawEmail],
    labels: list[GroundTruthRecord],
    *,
    cache: ExtractionCache,
    model: str,
    only_cached: bool,
    max_live_calls: int,
    delay: float,
    restrict_ids: set[str] | None = None,
) -> tuple[EvalSummary, int]:
    graph = build_pipeline(
        cache=cache,
        model=model,
        prompt_version=PROMPT_VERSION,
        allow_live_calls=not only_cached and max_live_calls > 0,
    )
    preds: list[EmailPrediction] = []
    eval_labels: list[GroundTruthRecord] = []
    label_map = {lbl.email_id: lbl for lbl in labels}
    live_calls = 0

    for email in emails:
        if restrict_ids is not None and email.email_id not in restrict_ids:
            continue
        normalized = normalize_email(email)
        decision = prefilter(normalized)
        is_cached = (
            cache.get(
                content_hash=normalized.content_hash,
                prompt_version=PROMPT_VERSION,
                model=model,
            )
            is not None
        )
        if decision.keep and not is_cached and (only_cached or live_calls >= max_live_calls):
            continue
        if decision.keep and not is_cached and live_calls > 0 and delay > 0:
            time.sleep(delay)

        state = run_email(graph, email)
        if state["outcome"] == "filtered_out":
            result: ExtractionResult | None = ExtractionResult(email_type=EmailType.OTHER, items=[])
            from_cache = False
        else:
            result = state.get("extraction")
            from_cache = bool(state.get("from_cache"))
            if not from_cache:
                live_calls += 1

        had_retry = state.get("retry_count", 0) > 0
        val_failed = bool(state.get("validation_errors"))
        preds.append(
            EmailPrediction(
                email_id=email.email_id,
                result=result,
                latency_ms=float(state.get("latency_ms", 0.0)),
                usage=state.get("usage"),
                had_retry=had_retry,
                retry_recovered=had_retry and not val_failed,
                validation_failed=val_failed,
                from_cache=from_cache,
            )
        )
        eval_labels.append(label_map[email.email_id])

    summary = compute_metrics(
        system=f"langgraph_pipeline ({PROMPT_VERSION})",
        split=split,
        labels=eval_labels,
        predictions=preds,
    )
    return summary, live_calls


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["train", "test"], default="train")
    parser.add_argument(
        "--system",
        choices=["regex", "zero_shot", "pipeline", "all"],
        default="all",
    )
    parser.add_argument("--only-cached", action="store_true")
    parser.add_argument("--max-live-calls", type=int, default=0)
    parser.add_argument("--delay", type=float, default=6.5)
    parser.add_argument(
        "--ids",
        default=None,
        help="Optional comma-separated email_ids to evaluate a small matched subset.",
    )
    parser.add_argument("--confirm-frozen-test", action="store_true")
    parser.add_argument("--report", default="docs/eval-report.md")
    args = parser.parse_args()

    if args.split == "test" and not args.confirm_frozen_test:
        raise SystemExit(
            "Refusing to run on frozen test split without --confirm-frozen-test. "
            "Tune on --split train only, then run test once."
        )

    source = FileEmailSource(f"data/{args.split}")
    emails = source.fetch_emails()
    labels = source.load_labels()
    cache = ExtractionCache(DEFAULT_CACHE_PATH)
    model = get_configured_model()
    restrict_ids = {eid.strip() for eid in args.ids.split(",") if eid.strip()} if args.ids else None

    summaries: list[EvalSummary] = []
    notes: list[str] = []

    if args.system in {"regex", "all"}:
        subset_emails = [e for e in emails if restrict_ids is None or e.email_id in restrict_ids]
        subset_labels = [
            lbl for lbl in labels if restrict_ids is None or lbl.email_id in restrict_ids
        ]
        summaries.append(_run_regex(args.split, subset_emails, subset_labels))

    if args.system in {"zero_shot", "all"}:
        s, live = _run_zero_shot(
            args.split,
            emails,
            labels,
            cache=cache,
            model=model,
            only_cached=args.only_cached,
            max_live_calls=args.max_live_calls,
            delay=args.delay,
            restrict_ids=restrict_ids,
        )
        summaries.append(s)
        notes.append(f"zero_shot live API calls this run: {live} (cache hits: {s.cache_hits})")

    if args.system in {"pipeline", "all"}:
        s, live = _run_pipeline(
            args.split,
            emails,
            labels,
            cache=cache,
            model=model,
            only_cached=args.only_cached,
            max_live_calls=args.max_live_calls,
            delay=args.delay,
            restrict_ids=restrict_ids,
        )
        summaries.append(s)
        notes.append(f"pipeline live API calls this run: {live} (cache hits: {s.cache_hits})")

    notes.append(
        "Cost/email uses Gemini 2.5 Flash paid-tier reference pricing "
        "($0.30/1M input, $2.50/1M output); free-tier actual charge is $0.00."
    )
    notes.append(
        "Synthetic data is cleaner than real inbox traffic, so reported accuracy is optimistic."
    )

    report = render_markdown_report("Reccur Evaluation Report", summaries, notes)
    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report, encoding="utf-8")
    print(report)
    print(f"Wrote report to {report_path}")


if __name__ == "__main__":
    main()
