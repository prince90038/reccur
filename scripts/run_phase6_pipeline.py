"""Print the Phase 6 LangGraph diagram and run the pipeline over data/train safely.

Defaults to --max-live-calls 0 so free-tier Gemini quota is never spent unexpectedly.
Pass --max-live-calls N --delay 6.5 to populate uncached emails gradually.
"""

from __future__ import annotations

import argparse
import time
from collections import Counter

from reccur.cleaning import normalize_email, prefilter
from reccur.email_source import FileEmailSource
from reccur.extractor import (
    DEFAULT_CACHE_PATH,
    PROMPT_VERSION,
    ExtractionCache,
    get_configured_model,
)
from reccur.pipeline import build_pipeline, run_email


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", default="train", choices=["train", "test"])
    parser.add_argument("--limit", type=int, default=None, help="Max emails to process.")
    parser.add_argument(
        "--max-live-calls",
        type=int,
        default=0,
        help="Cap on uncached live Gemini calls (default: 0 for free-tier safety).",
    )
    parser.add_argument("--delay", type=float, default=6.5, help="Delay between live calls (s).")
    parser.add_argument("--show-diagram", action="store_true", help="Print Mermaid graph diagram.")
    args = parser.parse_args()

    cache = ExtractionCache(DEFAULT_CACHE_PATH)
    model = get_configured_model()
    graph = build_pipeline(
        cache=cache,
        model=model,
        prompt_version=PROMPT_VERSION,
        allow_live_calls=args.max_live_calls > 0,
    )

    if args.show_diagram:
        print("=== LangGraph Mermaid Diagram ===")
        print(graph.get_graph().draw_mermaid())
        print()

    emails = FileEmailSource(f"data/{args.split}").fetch_emails(limit=args.limit)
    outcomes: Counter[str] = Counter()
    review_reasons: Counter[str] = Counter()
    live_calls = 0
    cache_hits = 0
    skipped_uncached = 0

    for email in emails:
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
        if decision.keep and not is_cached and args.max_live_calls <= live_calls:
            skipped_uncached += 1
            outcomes["skipped_uncached"] += 1
            continue

        if decision.keep and not is_cached and live_calls > 0 and args.delay > 0:
            time.sleep(args.delay)

        state = run_email(graph, email)
        outcomes[state["outcome"]] += 1
        if state.get("review_reason"):
            review_reasons[state["review_reason"]] += 1
        if state["outcome"] != "filtered_out":
            if state.get("from_cache"):
                cache_hits += 1
            else:
                live_calls += 1

    print(f"Split: {args.split} | model={model} | prompt={PROMPT_VERSION}")
    print(f"Emails inspected: {len(emails)}")
    print(
        f"Live calls: {live_calls} | Cache hits: {cache_hits} "
        f"| Skipped uncached: {skipped_uncached}"
    )
    print("Outcomes:", dict(sorted(outcomes.items())))
    if review_reasons:
        print("Review reasons:", dict(sorted(review_reasons.items())))


if __name__ == "__main__":
    main()
