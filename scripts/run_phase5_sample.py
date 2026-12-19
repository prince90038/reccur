"""Run Phase 5 extraction on a small stratified training sample with free-tier pacing."""

from __future__ import annotations

import argparse
import time

from pydantic import ValidationError

from reccur.cleaning import normalize_email
from reccur.email_source import FileEmailSource, GroundTruthRecord
from reccur.extractor import (
    DEFAULT_CACHE_PATH,
    PROMPT_VERSION,
    ExtractionCache,
    GeminiClient,
    extract_with_metadata,
    get_configured_model,
)


def _select_sample(labels: list[GroundTruthRecord], count: int) -> list[GroundTruthRecord]:
    """Pick a diverse sample covering all email types and hard cases."""
    selected: list[GroundTruthRecord] = []
    seen_buckets: set[tuple[str, bool, bool, bool]] = set()
    for label in labels:
        bucket = (
            label.email_type.value,
            "multi_item" in label.tags,
            "upi_autopay" in label.tags,
            "no_amount" in label.tags,
        )
        if bucket not in seen_buckets:
            seen_buckets.add(bucket)
            selected.append(label)
        if len(selected) >= count:
            return selected

    selected_ids = {lbl.email_id for lbl in selected}
    for label in labels:
        if label.email_id not in selected_ids:
            selected.append(label)
        if len(selected) >= count:
            break
    return selected


def _compare(label: GroundTruthRecord, outcome_result) -> list[str]:
    issues: list[str] = []
    if outcome_result.email_type != label.email_type:
        issues.append(
            f"email_type mismatch: got={outcome_result.email_type.value} "
            f"exp={label.email_type.value}"
        )
    if len(outcome_result.items) != len(label.expected_items):
        issues.append(
            f"item count mismatch: got={len(outcome_result.items)} exp={len(label.expected_items)}"
        )
        return issues

    for idx, (got, exp) in enumerate(zip(outcome_result.items, label.expected_items, strict=True)):
        if got.merchant.lower() != exp.merchant.lower():
            issues.append(f"item[{idx}].merchant: got={got.merchant!r} exp={exp.merchant!r}")
        if got.amount != exp.amount:
            issues.append(f"item[{idx}].amount: got={got.amount} exp={exp.amount}")
        if got.currency != exp.currency:
            issues.append(f"item[{idx}].currency: got={got.currency} exp={exp.currency}")
        if got.frequency != exp.frequency:
            issues.append(
                f"item[{idx}].frequency: got={got.frequency.value} exp={exp.frequency.value}"
            )
        if got.event_date != exp.event_date:
            issues.append(f"item[{idx}].event_date: got={got.event_date} exp={exp.event_date}")
        if got.next_renewal_date != exp.next_renewal_date:
            issues.append(
                f"item[{idx}].next_renewal_date: "
                f"got={got.next_renewal_date} exp={exp.next_renewal_date}"
            )
    return issues


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=20, help="Number of training emails to run.")
    parser.add_argument(
        "--delay",
        type=float,
        default=4.5,
        help="Seconds to sleep between live API calls (free-tier pacing).",
    )
    parser.add_argument(
        "--max-live-calls",
        type=int,
        default=20,
        help="Safety cap on live API calls in one run.",
    )
    parser.add_argument(
        "--cache-path",
        default=str(DEFAULT_CACHE_PATH),
        help="Path to the extraction response cache JSON file.",
    )
    args = parser.parse_args()

    source = FileEmailSource("data/train")
    emails = {e.email_id: e for e in source.fetch_emails()}
    sample = _select_sample(source.load_labels(), args.count)

    model = get_configured_model()
    cache = ExtractionCache(args.cache_path)
    client: GeminiClient | None = None

    live_calls = 0
    cache_hits = 0
    failures = 0

    print(f"Running {len(sample)} training emails | model={model} | prompt={PROMPT_VERSION}")
    for idx, label in enumerate(sample, start=1):
        normalized = normalize_email(emails[label.email_id])
        cached = cache.get(
            content_hash=normalized.content_hash,
            prompt_version=PROMPT_VERSION,
            model=model,
        )
        if cached is None:
            if live_calls >= args.max_live_calls:
                print(f"STOP: reached --max-live-calls={args.max_live_calls}")
                break
            if live_calls > 0 and args.delay > 0:
                time.sleep(args.delay)
            if client is None:
                client = GeminiClient()

        try:
            outcome = extract_with_metadata(
                normalized.clean_text,
                content_hash=normalized.content_hash,
                prompt_version=PROMPT_VERSION,
                model=model,
                cache=cache,
                client=client,
            )
        except ValidationError as exc:
            live_calls += 1
            failures += 1
            print(f"[{idx:02d}] {label.email_id} ({label.email_type.value}) -> VALIDATION_ERROR")
            print(f"     {exc.errors()}")
            continue

        if outcome.from_cache:
            cache_hits += 1
            tag = "CACHE"
        else:
            live_calls += 1
            tag = f"LIVE {outcome.latency_ms:.0f}ms"

        issues = _compare(label, outcome.result)
        status = "OK" if not issues else "DIFF"
        if issues:
            failures += 1
        print(f"[{idx:02d}] {label.email_id} ({label.email_type.value}) [{tag}] -> {status}")
        for issue in issues:
            print(f"     - {issue}")

    print(
        f"\nSummary: total={len(sample)} | live_calls={live_calls} "
        f"| cache_hits={cache_hits} | diffs_or_errors={failures}"
    )


if __name__ == "__main__":
    main()
