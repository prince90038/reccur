"""Deterministic subscription insights and opt-in cached Gemini brief generator."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from reccur import chat_tools, services
from reccur.chat_agent import ChatModelClient, find_ungrounded_numbers
from reccur.db.models import Payment, ReviewQueueItem, SubscriptionEvent

DEFAULT_INSIGHTS_CACHE_PATH = Path("data/cache/insights.json")
INSIGHTS_PROMPT_VERSION = "insights_v1"

_TWO_PLACES = Decimal("0.01")
_ANNUAL_MULTIPLIER: dict[str, Decimal] = {
    "weekly": Decimal("52"),
    "monthly": Decimal("12"),
    "quarterly": Decimal("4"),
    "yearly": Decimal("1"),
}

INSIGHTS_SYSTEM_PROMPT = """You are Reccur's subscription insights analyst.

STRICT GROUNDING RULES:
- Summarize the provided JSON snapshot into 3 to 4 crisp, actionable bullet points (`- ...`).
- Use ONLY numbers and facts present in the JSON snapshot. NEVER invent, guess, estimate, or
  round amounts into new totals, and NEVER convert between currencies (no FX mixing).
- Always include the currency code (e.g., INR, USD) next to monetary amounts.
- Call out the highest-impact items first: duplicate/split-account merchants (note cautiously that
  different account hints may be card-hint splits rather than true double billing), stale
  subscriptions, upcoming 7-day renewals, price hikes/failed charges, and pending review or
  unknown-cycle items skewing totals.
- Keep each bullet to 1–2 short sentences with no intro or outro text.
"""


@dataclass(frozen=True)
class InsightHighlight:
    """Compact deterministic insight chip rendered above the dashboard tabs."""

    level: str  # "info" | "warn" | "alert"
    category: str
    title: str
    detail: str
    action_type: str | None = None  # "filter_merchant" | "tab_upcoming" | "tab_review" | None
    action_target: str | None = None


@dataclass(frozen=True)
class InsightsSnapshot:
    """All deterministic facts derived from PostgreSQL plus compact UI highlights."""

    as_of: str
    snapshot_hash: str
    facts: dict[str, Any]
    highlights: list[InsightHighlight]


@dataclass(frozen=True)
class AiInsightsResult:
    """Cached or freshly generated AI brief validated against the deterministic snapshot."""

    summary: str
    bullets: list[str]
    ungrounded_numbers: list[str]
    snapshot_hash: str
    cached: bool
    generated_at: str


def _q2(value: Decimal) -> Decimal:
    return value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def _compute_snapshot_hash(facts: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"prompt_version": INSIGHTS_PROMPT_VERSION, "facts": facts},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def build_insights_snapshot(
    session: Session,
    *,
    as_of: date | None = None,
) -> InsightsSnapshot:
    """Build a deterministic JSON-serializable insights snapshot with zero LLM calls."""
    today = as_of or date.today()
    active_subs = services.list_subscriptions(session, status="active")
    spend_rows = services.get_spend_summary(session)
    upcoming_30 = services.list_upcoming_payments(session, days=30, as_of=today)
    upcoming_7 = services.list_upcoming_payments(session, days=7, as_of=today)
    stale_rows = chat_tools.find_stale_subscriptions(session, as_of=today)

    # Top merchants per currency (normalized to monthly recurring spend).
    merchant_monthly: dict[str, dict[str, dict[str, Any]]] = {}
    currency_total_monthly: dict[str, Decimal] = {}
    dup_groups: dict[tuple[str, str], dict[str, Any]] = {}

    unknown_freq_count = 0
    missing_renewal_count = 0

    for sub in active_subs:
        if sub.frequency == "unknown":
            unknown_freq_count += 1
        if sub.frequency in _ANNUAL_MULTIPLIER and sub.next_renewal_date is None:
            missing_renewal_count += 1

        dup_key = (sub.currency, sub.display_name)
        dup_entry = dup_groups.setdefault(
            dup_key,
            {
                "merchant": sub.display_name,
                "currency": sub.currency,
                "count": 0,
                "account_hints": [],
                "amounts": [],
            },
        )
        dup_entry["count"] += 1
        if sub.account_hint and sub.account_hint not in dup_entry["account_hints"]:
            dup_entry["account_hints"].append(sub.account_hint)
        if sub.amount is not None:
            dup_entry["amounts"].append(str(_q2(sub.amount)))

        mult = _ANNUAL_MULTIPLIER.get(sub.frequency)
        if mult is None or sub.amount is None:
            continue
        monthly = (sub.amount * mult) / Decimal("12")
        currency_total_monthly[sub.currency] = (
            currency_total_monthly.get(sub.currency, Decimal("0.00")) + monthly
        )
        bucket = merchant_monthly.setdefault(sub.currency, {})
        entry = bucket.setdefault(
            sub.display_name,
            {"name": sub.display_name, "monthly": Decimal("0.00"), "count": 0},
        )
        entry["monthly"] += monthly
        entry["count"] += 1

    top_merchants: dict[str, list[dict[str, Any]]] = {}
    for currency, bucket in sorted(merchant_monthly.items()):
        total = currency_total_monthly.get(currency, Decimal("0.00"))
        ranked = sorted(bucket.values(), key=lambda r: r["monthly"], reverse=True)[:3]
        top_merchants[currency] = [
            {
                "name": item["name"],
                "monthly": str(_q2(item["monthly"])),
                "share_pct": (
                    float((item["monthly"] / total * Decimal("100")).quantize(Decimal("0.1")))
                    if total > 0
                    else 0.0
                ),
                "count": item["count"],
            }
            for item in ranked
        ]

    duplicates = sorted(
        (entry for entry in dup_groups.values() if entry["count"] >= 2),
        key=lambda r: (-r["count"], r["currency"], r["merchant"]),
    )

    upcoming_totals: dict[str, Decimal] = {}
    for sub in upcoming_30:
        if sub.amount is not None:
            upcoming_totals[sub.currency] = (
                upcoming_totals.get(sub.currency, Decimal("0.00")) + sub.amount
            )

    pending_review_count = len(
        session.execute(select(ReviewQueueItem.id).where(ReviewQueueItem.resolved.is_(False)))
        .scalars()
        .all()
    )

    recent_events_rows = (
        session.execute(
            select(SubscriptionEvent)
            .order_by(SubscriptionEvent.occurred_on.desc(), SubscriptionEvent.id.desc())
            .limit(10)
        )
        .scalars()
        .all()
    )
    sub_names = {sub.id: sub.display_name for sub in services.list_subscriptions(session)}
    recent_events = [
        {
            "merchant": sub_names.get(ev.subscription_id, f"#{ev.subscription_id}"),
            "event_type": ev.event_type,
            "old_amount": str(ev.old_amount) if ev.old_amount is not None else None,
            "new_amount": str(ev.new_amount) if ev.new_amount is not None else None,
            "occurred_on": ev.occurred_on.isoformat(),
        }
        for ev in recent_events_rows
        if ev.event_type in {"price_change", "trial_ending", "cancellation"}
    ]

    failed_rows = (
        session.execute(
            select(Payment)
            .where(Payment.event_type == "failed")
            .order_by(Payment.occurred_on.desc(), Payment.id.desc())
            .limit(5)
        )
        .scalars()
        .all()
    )
    failed_payments = [
        {
            "merchant": sub_names.get(p.subscription_id, f"#{p.subscription_id}"),
            "currency": p.currency,
            "amount": str(_q2(p.amount)),
            "occurred_on": p.occurred_on.isoformat(),
        }
        for p in failed_rows
    ]

    facts: dict[str, Any] = {
        "as_of": today.isoformat(),
        "active_subscription_count": len(active_subs),
        "currencies": [
            {
                "currency": item.currency,
                "active_subscriptions": item.active_subscriptions,
                "monthly_recurring": str(item.monthly_recurring),
                "yearly_recurring": str(item.yearly_recurring),
                "net_spend": str(item.net_spend),
            }
            for item in spend_rows
        ],
        "top_merchants_by_currency": top_merchants,
        "possible_duplicates": duplicates,
        "stale_subscriptions": [
            {
                "merchant": row["display_name"],
                "currency": row["currency"],
                "amount": row["amount"],
                "frequency": row["frequency"],
                "days_since_last_charge": row["days_since_last_charge"],
            }
            for row in stale_rows
        ],
        "upcoming_7d_count": len(upcoming_7),
        "upcoming_30d_count": len(upcoming_30),
        "upcoming_30d_totals": {k: str(_q2(v)) for k, v in sorted(upcoming_totals.items())},
        "upcoming_30d_items": [
            {
                "merchant": sub.display_name,
                "currency": sub.currency,
                "amount": str(_q2(sub.amount)) if sub.amount is not None else None,
                "next_renewal_date": (
                    sub.next_renewal_date.isoformat() if sub.next_renewal_date else None
                ),
            }
            for sub in upcoming_30[:8]
        ],
        "recent_events": recent_events,
        "failed_payments": failed_payments,
        "data_quality": {
            "pending_review_count": pending_review_count,
            "unknown_frequency_count": unknown_freq_count,
            "missing_renewal_date_count": missing_renewal_count,
        },
    }

    highlights: list[InsightHighlight] = []
    if duplicates:
        first = duplicates[0]
        hints = ", ".join(first["account_hints"][:3]) if first["account_hints"] else "varying hints"
        names = ", ".join(f"{d['merchant']} (×{d['count']})" for d in duplicates[:3])
        dup_s = "s" if len(duplicates) != 1 else ""
        highlights.append(
            InsightHighlight(
                level="warn",
                category="duplicates",
                title=f"{len(duplicates)} duplicate merchant group{dup_s}",
                detail=(
                    f"{names} — check account hints ({hints}) for "
                    "duplicate billing or different card labels."
                ),
                action_type="filter_merchant",
                action_target=first["merchant"],
            )
        )

    if failed_payments:
        fp = failed_payments[0]
        fail_s = "s" if len(failed_payments) != 1 else ""
        highlights.append(
            InsightHighlight(
                level="alert",
                category="failed_payment",
                title=f"{len(failed_payments)} failed payment{fail_s}",
                detail=(
                    f"Latest: {fp['merchant']} ({fp['currency']} {fp['amount']}) "
                    f"on {fp['occurred_on']}."
                ),
            )
        )

    price_changes = [ev for ev in recent_events if ev["event_type"] == "price_change"]
    if price_changes:
        ev = price_changes[0]
        delta = (
            f"{ev['old_amount']} → {ev['new_amount']}"
            if ev["old_amount"] and ev["new_amount"]
            else "amount updated"
        )
        highlights.append(
            InsightHighlight(
                level="warn",
                category="price_change",
                title=f"{len(price_changes)} price change{'s' if len(price_changes) != 1 else ''}",
                detail=f"{ev['merchant']}: {delta} ({ev['occurred_on']}).",
                action_type="filter_merchant",
                action_target=ev["merchant"],
            )
        )

    if stale_rows:
        names = ", ".join(r["display_name"] for r in stale_rows[:3])
        highlights.append(
            InsightHighlight(
                level="warn",
                category="stale",
                title=f"{len(stale_rows)} stale subscription{'s' if len(stale_rows) != 1 else ''}",
                detail=f"No recent charge for {names} beyond 1.5× billing cycle.",
            )
        )

    if upcoming_7:
        highlights.append(
            InsightHighlight(
                level="info",
                category="upcoming",
                title=f"{len(upcoming_7)} renewal{'s' if len(upcoming_7) != 1 else ''} in 7 days",
                detail=f"{len(upcoming_30)} total scheduled within the next 30 days.",
                action_type="tab_upcoming",
            )
        )

    for currency, leaders in top_merchants.items():
        if len(leaders) >= 2:
            combined = round(leaders[0]["share_pct"] + leaders[1]["share_pct"], 1)
            highlights.append(
                InsightHighlight(
                    level="info",
                    category="concentration",
                    title=f"{currency} top 2 = {combined:.1f}%",
                    detail=(
                        f"{leaders[0]['name']} ({leaders[0]['share_pct']:.1f}%) + "
                        f"{leaders[1]['name']} ({leaders[1]['share_pct']:.1f}%)."
                    ),
                    action_type="filter_merchant",
                    action_target=leaders[0]["name"],
                )
            )

    if pending_review_count > 0:
        rev_s = "s" if pending_review_count != 1 else ""
        highlights.append(
            InsightHighlight(
                level="warn",
                category="review",
                title=f"{pending_review_count} pending review item{rev_s}",
                detail="Human review items are excluded from spend totals until resolved.",
                action_type="tab_review",
            )
        )
    elif unknown_freq_count > 0:
        unk_s = "s" if unknown_freq_count != 1 else ""
        highlights.append(
            InsightHighlight(
                level="info",
                category="data_quality",
                title=f"{unknown_freq_count} unknown billing cycle{unk_s}",
                detail=(
                    "Active rows without a billing cycle are excluded from recurring projections."
                ),
            )
        )

    return InsightsSnapshot(
        as_of=today.isoformat(),
        snapshot_hash=_compute_snapshot_hash(facts),
        facts=facts,
        highlights=highlights,
    )


def _read_cache(cache_path: Path) -> dict[str, Any]:
    if not cache_path.is_file():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_cache(cache_path: Path, data: dict[str, Any]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cache_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp_path.replace(cache_path)


def _extract_bullets(text: str) -> list[str]:
    bullets: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(("- ", "* ")):
            bullets.append(line[2:].strip())
    return bullets


_GROUNDING_WINDOW_CONTEXT = "upcoming 7 days 30 days"


def _validate_numbers(summary: str, facts: dict[str, Any]) -> list[str]:
    return find_ungrounded_numbers(summary, [facts], question=_GROUNDING_WINDOW_CONTEXT)


def get_cached_ai_insights(
    snapshot_hash: str,
    *,
    cache_path: Path = DEFAULT_INSIGHTS_CACHE_PATH,
    facts: dict[str, Any] | None = None,
) -> AiInsightsResult | None:
    """Return a cached AI insights entry if present for this snapshot hash."""
    store = _read_cache(cache_path)
    entry = store.get(snapshot_hash)
    if not isinstance(entry, dict) or not entry.get("summary"):
        return None
    summary = str(entry["summary"])
    ungrounded = (
        _validate_numbers(summary, facts)
        if facts is not None
        else [str(n) for n in entry.get("ungrounded_numbers", [])]
    )
    return AiInsightsResult(
        summary=summary,
        bullets=[str(b) for b in entry.get("bullets", [])],
        ungrounded_numbers=ungrounded,
        snapshot_hash=snapshot_hash,
        cached=True,
        generated_at=str(entry.get("generated_at", "")),
    )


def generate_ai_insights(
    snapshot: InsightsSnapshot,
    *,
    model: ChatModelClient,
    cache_path: Path = DEFAULT_INSIGHTS_CACHE_PATH,
    force_refresh: bool = False,
) -> AiInsightsResult:
    """Generate (or return cached) grounded AI bullets from a deterministic InsightsSnapshot."""
    if not force_refresh:
        cached = get_cached_ai_insights(
            snapshot.snapshot_hash,
            cache_path=cache_path,
            facts=snapshot.facts,
        )
        if cached is not None:
            return cached

    payload_text = json.dumps(snapshot.facts, indent=2, default=str)
    turn = model.invoke(
        system_prompt=INSIGHTS_SYSTEM_PROMPT,
        messages=[
            {
                "role": "user",
                "content": f"Analyze this Reccur subscription snapshot:\n\n{payload_text}",
            }
        ],
        tools=[],
    )
    summary = (turn.text or "").strip()
    if not summary:
        summary = "- No additional insights could be generated from the current snapshot."
    bullets = _extract_bullets(summary)
    ungrounded = _validate_numbers(summary, snapshot.facts)
    generated_at = datetime.now(UTC).isoformat()

    store = _read_cache(cache_path)
    store[snapshot.snapshot_hash] = {
        "summary": summary,
        "bullets": bullets,
        "ungrounded_numbers": ungrounded,
        "generated_at": generated_at,
    }
    _write_cache(cache_path, store)

    return AiInsightsResult(
        summary=summary,
        bullets=bullets,
        ungrounded_numbers=ungrounded,
        snapshot_hash=snapshot.snapshot_hash,
        cached=False,
        generated_at=generated_at,
    )
