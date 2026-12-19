"""Plain Python SQL-backed tools exposed to the Phase 11 chat agent."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from reccur import services
from reccur.db.models import Payment, Subscription, SubscriptionEvent
from reccur.persistence import normalize_merchant

_CYCLE_DAYS: dict[str, int] = {
    "weekly": 7,
    "monthly": 30,
    "quarterly": 90,
    "yearly": 365,
}
_ANNUAL_MULTIPLIER: dict[str, Decimal] = {
    "weekly": Decimal("52"),
    "monthly": Decimal("12"),
    "quarterly": Decimal("4"),
    "yearly": Decimal("1"),
}
_HIGH_ANNUAL_THRESHOLD: dict[str, Decimal] = {
    "INR": Decimal("10000"),
    "USD": Decimal("120"),
    "EUR": Decimal("120"),
}


def _sub_to_dict(sub: Subscription) -> dict[str, Any]:
    return {
        "id": sub.id,
        "merchant": sub.merchant,
        "display_name": sub.display_name,
        "plan_name": sub.plan_name,
        "account_hint": sub.account_hint,
        "currency": sub.currency,
        "amount": str(sub.amount) if sub.amount is not None else None,
        "frequency": sub.frequency,
        "status": sub.status,
        "first_seen": sub.first_seen.isoformat(),
        "last_charge_date": sub.last_charge_date.isoformat() if sub.last_charge_date else None,
        "next_renewal_date": sub.next_renewal_date.isoformat() if sub.next_renewal_date else None,
    }


def list_active_subscriptions(session: Session) -> list[dict[str, Any]]:
    """Return all active subscriptions."""
    return [_sub_to_dict(sub) for sub in services.list_subscriptions(session, status="active")]


def get_upcoming_payments(
    session: Session,
    *,
    days: int = 30,
    as_of: date | None = None,
) -> list[dict[str, Any]]:
    """Return active subscriptions renewing in the next `days` days."""
    bounded_days = max(1, min(365, int(days)))
    rows = services.list_upcoming_payments(session, days=bounded_days, as_of=as_of)
    return [_sub_to_dict(sub) for sub in rows]


def get_totals_per_currency(session: Session) -> list[dict[str, Any]]:
    """Return monthly recurring, yearly recurring, and net spend totals grouped per currency."""
    totals = services.get_spend_summary(session)
    return [
        {
            "currency": item.currency,
            "active_subscriptions": item.active_subscriptions,
            "monthly_recurring": str(item.monthly_recurring),
            "yearly_recurring": str(item.yearly_recurring),
            "net_spend": str(item.net_spend),
        }
        for item in totals
    ]


def find_stale_subscriptions(
    session: Session,
    *,
    as_of: date | None = None,
) -> list[dict[str, Any]]:
    """Find active subscriptions missing an expected charge beyond 1.5x the billing cycle."""
    today = as_of or date.today()
    stale: list[dict[str, Any]] = []
    for sub in services.list_subscriptions(session, status="active"):
        cycle = _CYCLE_DAYS.get(sub.frequency)
        if cycle is None or sub.last_charge_date is None:
            continue
        days_since = (today - sub.last_charge_date).days
        if days_since > cycle * 1.5:
            record = _sub_to_dict(sub)
            record["days_since_last_charge"] = days_since
            record["expected_cycle_days"] = cycle
            stale.append(record)
    return stale


def get_review_candidates(
    session: Session,
    *,
    as_of: date | None = None,
) -> list[dict[str, Any]]:
    """Surface active subscriptions worth reviewing (price hike, long-running, or high spend)."""
    today = as_of or date.today()
    price_change_ids = set(
        session.execute(
            select(SubscriptionEvent.subscription_id).where(
                SubscriptionEvent.event_type == "price_change"
            )
        )
        .scalars()
        .all()
    )

    candidates: list[dict[str, Any]] = []
    for sub in services.list_subscriptions(session, status="active"):
        reasons: list[str] = []
        if sub.id in price_change_ids:
            reasons.append("recent_price_increase")
        if (today - sub.first_seen).days >= 180:
            reasons.append("long_running")
        mult = _ANNUAL_MULTIPLIER.get(sub.frequency)
        if sub.amount is not None and mult is not None:
            annual = sub.amount * mult
            threshold = _HIGH_ANNUAL_THRESHOLD.get(sub.currency, Decimal("120"))
            if annual >= threshold:
                reasons.append("high_annual_spend")

        if reasons:
            record = _sub_to_dict(sub)
            record["review_reasons"] = reasons
            candidates.append(record)
    return candidates


def get_subscription_details(session: Session, *, name: str) -> dict[str, Any] | None:
    """Return full details, price history, and payments for a subscription matching `name`."""
    query_key = normalize_merchant(name)
    subs = services.list_subscriptions(session)
    match = next(
        (
            sub
            for sub in subs
            if sub.merchant == query_key
            or query_key in sub.merchant
            or name.strip().lower() in sub.display_name.lower()
        ),
        None,
    )
    if match is None:
        return None

    events = (
        session.execute(
            select(SubscriptionEvent)
            .where(SubscriptionEvent.subscription_id == match.id)
            .order_by(SubscriptionEvent.occurred_on.desc(), SubscriptionEvent.id.desc())
        )
        .scalars()
        .all()
    )
    payments = (
        session.execute(
            select(Payment)
            .where(Payment.subscription_id == match.id)
            .order_by(Payment.occurred_on.desc(), Payment.id.desc())
        )
        .scalars()
        .all()
    )
    details = _sub_to_dict(match)
    details["price_history"] = [
        {
            "event_type": ev.event_type,
            "old_amount": str(ev.old_amount) if ev.old_amount is not None else None,
            "new_amount": str(ev.new_amount) if ev.new_amount is not None else None,
            "occurred_on": ev.occurred_on.isoformat(),
            "source_email_id": ev.source_email_id,
        }
        for ev in events
    ]
    details["payments"] = [
        {
            "event_type": pay.event_type,
            "amount": str(pay.amount),
            "currency": pay.currency,
            "occurred_on": pay.occurred_on.isoformat(),
            "source_email_id": pay.source_email_id,
            "item_index": pay.item_index,
        }
        for pay in payments
    ]
    return details


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "list_active_subscriptions",
        "description": "List all currently active recurring subscriptions.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "get_upcoming_payments",
        "description": "List active subscriptions renewing within the next N days.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "days": {
                    "type": "INTEGER",
                    "description": "Look-ahead window in days (1-365, default 30).",
                }
            },
        },
    },
    {
        "name": "get_totals_per_currency",
        "description": (
            "Return monthly recurring, yearly recurring, and net spend totals grouped per currency."
        ),
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "find_stale_subscriptions",
        "description": (
            "Find active subscriptions whose expected charge is overdue beyond 1.5x billing cycle."
        ),
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "get_review_candidates",
        "description": (
            "Surface active subscriptions worth reviewing due to price increases, age, or spend."
        ),
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "get_subscription_details",
        "description": "Get details, price history, and payments for a named subscription.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "name": {"type": "STRING", "description": "Subscription or merchant name."}
            },
            "required": ["name"],
        },
    },
]


def build_tool_registry(
    session: Session,
    *,
    as_of: date | None = None,
) -> dict[str, Callable[..., Any]]:
    """Bind all 6 SQL tools to a SQLAlchemy Session and optional reference date."""
    return {
        "list_active_subscriptions": lambda: list_active_subscriptions(session),
        "get_upcoming_payments": lambda days=30: get_upcoming_payments(
            session, days=days, as_of=as_of
        ),
        "get_totals_per_currency": lambda: get_totals_per_currency(session),
        "find_stale_subscriptions": lambda: find_stale_subscriptions(session, as_of=as_of),
        "get_review_candidates": lambda: get_review_candidates(session, as_of=as_of),
        "get_subscription_details": lambda name="": get_subscription_details(session, name=name),
    }
