"""Dedupe, merge, and idempotent PostgreSQL persistence for extracted emails."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from reccur.db.models import Payment, ProcessedEmail, Subscription
from reccur.db.repositories import (
    enqueue_review_item,
    insert_payment,
    insert_subscription_event,
    upsert_processed_email,
)
from reccur.schemas import (
    NO_ITEM_EMAIL_TYPES,
    EmailType,
    EventType,
    ExtractedItem,
    ExtractionResult,
    Frequency,
)

PIPELINE_VERSION = "phase7_v1"
DEFAULT_CHARGE_DEDUPE_DAYS = 2

_SPACE_RE = re.compile(r"\s+")
_LEGAL_SUFFIX_RE = re.compile(
    r"\s+(?:pvt\.?\s*ltd\.?|private\s+limited|limited|ltd\.?|inc\.?|llc|corp\.?|co\.?|"
    r"india|billing|subscriptions?|services?)$",
    re.IGNORECASE,
)

_MERCHANT_ALIASES: dict[str, str] = {
    "hotstar": "disney+ hotstar",
    "disney hotstar": "disney+ hotstar",
    "disney+hotstar": "disney+ hotstar",
    "netflix.com": "netflix",
    "spotify ab": "spotify",
    "amazon.in": "amazon prime",
    "google play": "google one",
    "openai": "chatgpt plus",
    "icloud+": "apple icloud+",
    "jio fiber": "jiofiber",
}


def normalize_merchant(name: str) -> str:
    """Normalize merchant names into a stable lowercase dedupe key."""
    cleaned = _SPACE_RE.sub(" ", name).strip().lower()
    while True:
        stripped = _LEGAL_SUFFIX_RE.sub("", cleaned).strip(" ,.-")
        if not stripped or stripped == cleaned:
            break
        cleaned = stripped
    return _MERCHANT_ALIASES.get(cleaned, cleaned)


def _normalize_optional_plan(plan_name: str | None) -> str | None:
    if plan_name is None:
        return None
    cleaned = _SPACE_RE.sub(" ", plan_name).strip()
    return cleaned or None


def _normalize_account_hint(account_hint: str | None) -> str | None:
    if account_hint is None:
        return None
    cleaned = _SPACE_RE.sub(" ", account_hint).strip().upper()
    return cleaned or None


def _find_subscription(
    session: Session,
    *,
    merchant: str,
    currency: str,
    plan_name: str | None,
    account_hint: str | None,
) -> Subscription | None:
    stmt = select(Subscription).where(
        Subscription.merchant == merchant,
        Subscription.currency == currency,
        Subscription.plan_name.is_(None)
        if plan_name is None
        else func.lower(Subscription.plan_name) == plan_name.lower(),
        Subscription.account_hint.is_(None)
        if account_hint is None
        else Subscription.account_hint == account_hint,
    )
    return session.execute(stmt).scalar_one_or_none()


def has_nearby_charge(
    session: Session,
    *,
    subscription_id: int,
    amount: Decimal,
    currency: str,
    occurred_on: date,
    window_days: int = DEFAULT_CHARGE_DEDUPE_DAYS,
) -> bool:
    """Return True if an identical charge already exists within ±window_days."""
    start = occurred_on - timedelta(days=window_days)
    end = occurred_on + timedelta(days=window_days)
    stmt = select(Payment.id).where(
        Payment.subscription_id == subscription_id,
        Payment.event_type == EventType.CHARGE.value,
        Payment.amount == amount,
        Payment.currency == currency,
        Payment.occurred_on >= start,
        Payment.occurred_on <= end,
    )
    return session.execute(stmt).first() is not None


@dataclass
class PersistResult:
    """Outcome summary returned after persisting one extracted email."""

    email_id: str
    outcome: str
    subscription_ids: list[int] = field(default_factory=list)
    payments_inserted: int = 0
    payments_deduped: int = 0
    events_inserted: int = 0
    review_queue_id: int | None = None


def _resolve_currency(item: ExtractedItem, existing: Subscription | None) -> str:
    if item.currency is not None:
        return item.currency.upper()
    if existing is not None:
        return existing.currency
    # Fallback only for amount-less cancellation/trial emails with no prior record.
    return "USD"


def persist_extraction(
    session: Session,
    *,
    email_id: str,
    content_hash: str,
    received_date: date,
    extraction: ExtractionResult,
    pipeline_version: str = PIPELINE_VERSION,
    review_reason: str | None = None,
    item_index_offset: int = 0,
    skip_idempotency_check: bool = False,
) -> PersistResult:
    """Persist one validated ExtractionResult idempotently with dedupe and merge rules."""
    result = PersistResult(email_id=email_id, outcome="persisted")

    if not skip_idempotency_check:
        existing_by_id = session.execute(
            select(ProcessedEmail).where(
                ProcessedEmail.email_id == email_id,
                ProcessedEmail.pipeline_version == pipeline_version,
            )
        ).scalar_one_or_none()
        if existing_by_id is not None:
            result.outcome = "duplicate_email_id"
            return result

        existing_by_hash = session.execute(
            select(ProcessedEmail).where(
                ProcessedEmail.content_hash == content_hash,
                ProcessedEmail.email_id != email_id,
            )
        ).scalar_one_or_none()
        if existing_by_hash is not None:
            upsert_processed_email(
                session,
                email_id=email_id,
                content_hash=content_hash,
                pipeline_version=pipeline_version,
                classification=extraction.email_type.value,
                outcome="duplicate_content_hash",
            )
            result.outcome = "duplicate_content_hash"
            return result

    if review_reason is not None:
        row = enqueue_review_item(
            session,
            email_id=email_id,
            extracted_json=[item.model_dump(mode="json") for item in extraction.items],
            reason=review_reason,
        )
        upsert_processed_email(
            session,
            email_id=email_id,
            content_hash=content_hash,
            pipeline_version=pipeline_version,
            classification=extraction.email_type.value,
            outcome="review_queue",
        )
        result.outcome = "review_queue"
        result.review_queue_id = row.id
        return result

    if extraction.email_type in NO_ITEM_EMAIL_TYPES:
        upsert_processed_email(
            session,
            email_id=email_id,
            content_hash=content_hash,
            pipeline_version=pipeline_version,
            classification=extraction.email_type.value,
            outcome="non_subscription",
        )
        result.outcome = "non_subscription"
        return result

    for offset, item in enumerate(extraction.items):
        idx = item_index_offset + offset
        merchant_key = normalize_merchant(item.merchant)
        plan_name = _normalize_optional_plan(item.plan_name)
        account_hint = _normalize_account_hint(item.account_hint)
        occurred_on = item.event_date or received_date
        email_type = extraction.email_type

        # For amount-less cancellations/trials without currency, try matching by
        # merchant + plan + hint across any currency first so we update the real row.
        sub: Subscription | None = None
        if item.currency is not None:
            sub = _find_subscription(
                session,
                merchant=merchant_key,
                currency=item.currency.upper(),
                plan_name=plan_name,
                account_hint=account_hint,
            )
        else:
            candidates = (
                session.execute(
                    select(Subscription).where(
                        Subscription.merchant == merchant_key,
                        Subscription.plan_name.is_(None)
                        if plan_name is None
                        else func.lower(Subscription.plan_name) == plan_name.lower(),
                        Subscription.account_hint.is_(None)
                        if account_hint is None
                        else Subscription.account_hint == account_hint,
                    )
                )
                .scalars()
                .all()
            )
            if len(candidates) == 1:
                sub = candidates[0]

        currency = _resolve_currency(item, sub)
        wrote_price_change = False

        if sub is None:
            initial_status = "cancelled" if email_type == EmailType.CANCELLATION else "active"
            sub = Subscription(
                merchant=merchant_key,
                display_name=item.merchant.strip(),
                plan_name=plan_name,
                account_hint=account_hint,
                currency=currency,
                amount=item.amount,
                frequency=item.frequency.value,
                status=initial_status,
                first_seen=occurred_on,
                last_charge_date=occurred_on if email_type == EmailType.RECEIPT else None,
                next_renewal_date=item.next_renewal_date,
            )
            session.add(sub)
            session.flush()
        else:
            sub.first_seen = min(sub.first_seen, occurred_on)
            old_amount = sub.amount

            if (
                item.amount is not None
                and old_amount is not None
                and item.amount != old_amount
                and email_type
                in {EmailType.RECEIPT, EmailType.RENEWAL_REMINDER, EmailType.PRICE_CHANGE}
            ):
                insert_subscription_event(
                    session,
                    subscription_id=sub.id,
                    event_type="price_change",
                    old_amount=old_amount,
                    new_amount=item.amount,
                    occurred_on=occurred_on,
                    source_email_id=email_id,
                )
                result.events_inserted += 1
                wrote_price_change = True
                sub.amount = item.amount
            elif sub.amount is None and item.amount is not None:
                sub.amount = item.amount

            if sub.frequency == Frequency.UNKNOWN.value and item.frequency != Frequency.UNKNOWN:
                sub.frequency = item.frequency.value

            if item.next_renewal_date is not None and (
                sub.next_renewal_date is None or item.next_renewal_date > sub.next_renewal_date
            ):
                sub.next_renewal_date = item.next_renewal_date

            # Refunds, failures, reminders, and cancellations NEVER overwrite last_charge_date.
            if email_type == EmailType.RECEIPT and (
                sub.last_charge_date is None or occurred_on > sub.last_charge_date
            ):
                sub.last_charge_date = occurred_on

            if email_type == EmailType.CANCELLATION:
                sub.status = "cancelled"
            elif email_type == EmailType.RECEIPT:
                sub.status = "active"

            session.flush()

        result.subscription_ids.append(sub.id)

        if email_type == EmailType.RECEIPT and item.amount is not None:
            if has_nearby_charge(
                session,
                subscription_id=sub.id,
                amount=item.amount,
                currency=currency,
                occurred_on=occurred_on,
            ):
                result.payments_deduped += 1
            else:
                payment = insert_payment(
                    session,
                    subscription_id=sub.id,
                    event_type=EventType.CHARGE.value,
                    amount=item.amount,
                    currency=currency,
                    occurred_on=occurred_on,
                    source_email_id=email_id,
                    item_index=idx,
                )
                if payment is not None:
                    result.payments_inserted += 1
                else:
                    result.payments_deduped += 1
        elif email_type == EmailType.REFUND and item.amount is not None:
            payment = insert_payment(
                session,
                subscription_id=sub.id,
                event_type=EventType.REFUND.value,
                amount=item.amount,
                currency=currency,
                occurred_on=occurred_on,
                source_email_id=email_id,
                item_index=idx,
            )
            if payment is not None:
                result.payments_inserted += 1
        elif email_type == EmailType.PAYMENT_FAILED and item.amount is not None:
            payment = insert_payment(
                session,
                subscription_id=sub.id,
                event_type=EventType.FAILED.value,
                amount=item.amount,
                currency=currency,
                occurred_on=occurred_on,
                source_email_id=email_id,
                item_index=idx,
            )
            if payment is not None:
                result.payments_inserted += 1
        elif email_type == EmailType.PRICE_CHANGE and not wrote_price_change:
            insert_subscription_event(
                session,
                subscription_id=sub.id,
                event_type="price_change",
                old_amount=None,
                new_amount=item.amount,
                occurred_on=occurred_on,
                source_email_id=email_id,
            )
            result.events_inserted += 1
        elif email_type in {
            EmailType.RENEWAL_REMINDER,
            EmailType.TRIAL_ENDING,
            EmailType.CANCELLATION,
        }:
            insert_subscription_event(
                session,
                subscription_id=sub.id,
                event_type=email_type.value,
                old_amount=sub.amount,
                new_amount=item.amount,
                occurred_on=occurred_on,
                source_email_id=email_id,
            )
            result.events_inserted += 1

    if not skip_idempotency_check:
        upsert_processed_email(
            session,
            email_id=email_id,
            content_hash=content_hash,
            pipeline_version=pipeline_version,
            classification=extraction.email_type.value,
            outcome="persisted",
        )
    return result


def compute_net_spend(session: Session) -> dict[str, Decimal]:
    """Compute net successful spend per currency (charges minus refunds; excludes failed)."""
    rows = session.execute(
        select(Payment.currency, Payment.event_type, Payment.amount).where(
            Payment.event_type.in_([EventType.CHARGE.value, EventType.REFUND.value])
        )
    ).all()
    totals: dict[str, Decimal] = {}
    for currency, event_type, amount in rows:
        sign = Decimal("1") if event_type == EventType.CHARGE.value else Decimal("-1")
        totals[currency] = totals.get(currency, Decimal("0.00")) + (sign * amount)
    return totals
