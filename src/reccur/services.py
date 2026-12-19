"""Domain service layer shared by FastAPI endpoints, review loop, and chat agent tools."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from reccur.cleaning import normalize_email, prefilter
from reccur.db.models import ProcessedEmail, ReviewQueueItem, Subscription
from reccur.email_source import EmailSource
from reccur.extractor import (
    DEFAULT_CACHE_PATH,
    PROMPT_VERSION,
    ExtractionCache,
    get_configured_model,
)
from reccur.persistence import PIPELINE_VERSION, compute_net_spend, persist_extraction
from reccur.pipeline import revalidate_item, run_email
from reccur.schemas import NO_ITEM_EMAIL_TYPES, EmailType, ExtractedItem, ExtractionResult

_TWO_PLACES = Decimal("0.01")

_YEARLY_MULTIPLIER: dict[str, Decimal] = {
    "weekly": Decimal("52"),
    "monthly": Decimal("12"),
    "quarterly": Decimal("4"),
    "yearly": Decimal("1"),
}


@dataclass(frozen=True)
class CurrencySpend:
    """Spend metrics computed deterministically for a single currency."""

    currency: str
    active_subscriptions: int
    monthly_recurring: Decimal
    yearly_recurring: Decimal
    net_spend: Decimal


@dataclass
class ScanSummary:
    """Counts produced by running a scan over an EmailSource."""

    scanned: int = 0
    persisted: int = 0
    review_queue: int = 0
    filtered_out: int = 0
    non_subscription: int = 0
    duplicates: int = 0
    skipped_uncached: int = 0
    payments_inserted: int = 0
    events_inserted: int = 0


def list_subscriptions(session: Session, *, status: str | None = None) -> list[Subscription]:
    """List subscriptions, optionally filtered by status."""
    stmt = select(Subscription)
    if status is not None:
        stmt = stmt.where(Subscription.status == status)
    stmt = stmt.order_by(Subscription.currency, Subscription.display_name, Subscription.id)
    return list(session.execute(stmt).scalars().all())


def list_upcoming_payments(
    session: Session,
    *,
    days: int = 30,
    as_of: date | None = None,
) -> list[Subscription]:
    """List active subscriptions renewing between as_of and as_of + days."""
    today = as_of or date.today()
    horizon = today + timedelta(days=days)
    stmt = (
        select(Subscription)
        .where(
            Subscription.status == "active",
            Subscription.next_renewal_date.is_not(None),
            Subscription.next_renewal_date >= today,
            Subscription.next_renewal_date <= horizon,
        )
        .order_by(Subscription.next_renewal_date, Subscription.display_name)
    )
    return list(session.execute(stmt).scalars().all())


def get_spend_summary(session: Session) -> list[CurrencySpend]:
    """Compute per-currency recurring commitments and net payment totals (no FX conversion)."""
    active_subs = list_subscriptions(session, status="active")
    net_by_currency = compute_net_spend(session)

    yearly_totals: dict[str, Decimal] = {}
    counts: dict[str, int] = {}

    for sub in active_subs:
        counts[sub.currency] = counts.get(sub.currency, 0) + 1
        yearly_totals.setdefault(sub.currency, Decimal("0.00"))
        if sub.amount is not None and sub.frequency in _YEARLY_MULTIPLIER:
            yearly_totals[sub.currency] += sub.amount * _YEARLY_MULTIPLIER[sub.frequency]

    currencies = sorted(set(counts) | set(net_by_currency))
    summaries: list[CurrencySpend] = []
    for currency in currencies:
        yearly = yearly_totals.get(currency, Decimal("0.00")).quantize(
            _TWO_PLACES, rounding=ROUND_HALF_UP
        )
        monthly = (yearly / Decimal("12")).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
        net = net_by_currency.get(currency, Decimal("0.00")).quantize(
            _TWO_PLACES, rounding=ROUND_HALF_UP
        )
        summaries.append(
            CurrencySpend(
                currency=currency,
                active_subscriptions=counts.get(currency, 0),
                monthly_recurring=monthly,
                yearly_recurring=yearly,
                net_spend=net,
            )
        )
    return summaries


class ReviewNotFoundError(LookupError):
    """Raised when a review queue row does not exist."""


class ReviewAlreadyResolvedError(RuntimeError):
    """Raised when attempting to resolve an already-resolved review queue row."""


class ReviewValidationError(ValueError):
    """Raised when corrected review items fail schema or graph validation."""


@dataclass(frozen=True)
class ResolveReviewResult:
    """Summary returned after atomically resolving a review queue item."""

    review_id: int
    email_id: str
    action: str
    resolved: bool
    resolved_by: str
    items_persisted: int
    payments_inserted: int
    events_inserted: int


def list_review_items(
    session: Session,
    *,
    resolved: bool | None = None,
) -> list[ReviewQueueItem]:
    """List review queue entries, optionally filtered by resolution state."""
    stmt = select(ReviewQueueItem)
    if resolved is not None:
        stmt = stmt.where(ReviewQueueItem.resolved.is_(resolved))
    stmt = stmt.order_by(ReviewQueueItem.resolved, ReviewQueueItem.created_at, ReviewQueueItem.id)
    return list(session.execute(stmt).scalars().all())


def resolve_review_item(
    session: Session,
    *,
    review_id: int,
    action: Literal["approve", "edit", "drop"],
    email_type: EmailType = EmailType.RECEIPT,
    items: list[ExtractedItem] | None = None,
    resolved_by: str = "human",
    received_date: date | None = None,
    pipeline_version: str = PIPELINE_VERSION,
) -> ResolveReviewResult:
    """Atomically resolve a review queue row inside a single database transaction.

    Uses SELECT ... FOR UPDATE to prevent double-clicks or concurrent requests from
    inserting duplicate records; raises ReviewAlreadyResolvedError (409 Conflict)
    when already resolved.
    """
    row = session.execute(
        select(ReviewQueueItem).where(ReviewQueueItem.id == review_id).with_for_update()
    ).scalar_one_or_none()
    if row is None:
        raise ReviewNotFoundError(f"Review item {review_id} not found")
    if row.resolved:
        raise ReviewAlreadyResolvedError(f"Review item {review_id} is already resolved")

    proc = session.execute(
        select(ProcessedEmail).where(ProcessedEmail.email_id == row.email_id)
    ).scalar_one_or_none()
    fallback_hash = f"review:{row.email_id}".ljust(64, "0")
    content_hash = proc.content_hash if proc is not None else fallback_hash
    effective_date = received_date or (
        proc.processed_at.date() if proc is not None else date.today()
    )

    if action == "drop":
        row.resolved = True
        row.resolved_by = resolved_by
        row.resolved_at = datetime.now(UTC)
        if proc is not None:
            proc.outcome = "review_dropped"
        session.commit()
        return ResolveReviewResult(
            review_id=row.id,
            email_id=row.email_id,
            action=action,
            resolved=True,
            resolved_by=resolved_by,
            items_persisted=0,
            payments_inserted=0,
            events_inserted=0,
        )

    if action == "approve":
        try:
            candidate_items = [ExtractedItem.model_validate(raw) for raw in row.extracted_json]
        except ValidationError as exc:
            session.rollback()
            raise ReviewValidationError(f"Stored review items failed validation: {exc}") from exc
        if proc is not None:
            with contextlib.suppress(ValueError):
                email_type = EmailType(proc.classification)
    else:
        candidate_items = items or []

    if not candidate_items:
        session.rollback()
        raise ReviewValidationError("At least one item is required for approve/edit; use drop.")

    email_dt = datetime.combine(effective_date, time.min, tzinfo=UTC)
    total_payments = 0
    total_events = 0

    try:
        for idx, raw_item in enumerate(candidate_items):
            state = revalidate_item(
                email_id=row.email_id,
                email_type=email_type,
                item=raw_item,
                received_date=email_dt,
            )
            errors = state.get("validation_errors") or []
            if errors or state.get("extraction") is None:
                raise ReviewValidationError(
                    f"Item {idx} failed pipeline validation: {'; '.join(errors)}"
                )

            persisted = persist_extraction(
                session,
                email_id=row.email_id,
                content_hash=content_hash,
                received_date=effective_date,
                extraction=state["extraction"],
                pipeline_version=pipeline_version,
                item_index_offset=idx,
                skip_idempotency_check=True,
            )
            total_payments += persisted.payments_inserted
            total_events += persisted.events_inserted

        row.resolved = True
        row.resolved_by = resolved_by
        row.resolved_at = datetime.now(UTC)
        if proc is not None:
            proc.outcome = "review_approved" if action == "approve" else "review_edited"
        session.commit()
    except Exception:
        session.rollback()
        raise

    return ResolveReviewResult(
        review_id=row.id,
        email_id=row.email_id,
        action=action,
        resolved=True,
        resolved_by=resolved_by,
        items_persisted=len(candidate_items),
        payments_inserted=total_payments,
        events_inserted=total_events,
    )


def scan_emails(
    session: Session,
    *,
    source: EmailSource,
    graph: Any,
    limit: int = 20,
    cache: ExtractionCache | None = None,
    allow_live_calls: bool = False,
    model: str | None = None,
    prompt_version: str = PROMPT_VERSION,
    pipeline_version: str = PIPELINE_VERSION,
    reset_existing: bool = False,
) -> ScanSummary:
    """Fetch emails from source, run the LangGraph pipeline, and persist idempotently."""
    if reset_existing:
        session.execute(
            text(
                "TRUNCATE payments, subscription_events, subscriptions, "
                "processed_emails, review_queue RESTART IDENTITY CASCADE"
            )
        )
        session.commit()

    summary = ScanSummary()
    emails = source.fetch_emails(limit=limit)
    active_cache = cache if cache is not None else ExtractionCache(DEFAULT_CACHE_PATH)
    resolved_model = model or get_configured_model()

    for email in emails:
        summary.scanned += 1
        already_processed = session.execute(
            select(ProcessedEmail.email_id).where(
                ProcessedEmail.email_id == email.email_id,
                ProcessedEmail.pipeline_version == pipeline_version,
            )
        ).first()
        if already_processed is not None:
            summary.duplicates += 1
            continue

        normalized = normalize_email(email)
        decision = prefilter(normalized)
        if not decision.keep:
            persist_extraction(
                session,
                email_id=email.email_id,
                content_hash=normalized.content_hash,
                received_date=email.received_at.date(),
                extraction=ExtractionResult(email_type=EmailType.OTHER, items=[]),
                pipeline_version=pipeline_version,
            )
            summary.filtered_out += 1
            continue

        if (
            not allow_live_calls
            and active_cache.get(
                content_hash=normalized.content_hash,
                prompt_version=prompt_version,
                model=resolved_model,
            )
            is None
        ):
            summary.skipped_uncached += 1
            continue

        state = run_email(graph, email)
        extraction: ExtractionResult | None = state.get("extraction")
        if extraction is None:
            # Exhausted validation retries route to review queue with empty items list.
            extraction = ExtractionResult(email_type=EmailType.OTHER, items=[])
            review_reason = state.get("review_reason") or "validation_failed"
        else:
            review_reason = state.get("review_reason")

        persisted = persist_extraction(
            session,
            email_id=email.email_id,
            content_hash=normalized.content_hash,
            received_date=email.received_at.date(),
            extraction=extraction,
            pipeline_version=pipeline_version,
            review_reason=review_reason,
        )
        summary.payments_inserted += persisted.payments_inserted
        summary.events_inserted += persisted.events_inserted

        if persisted.outcome == "review_queue":
            summary.review_queue += 1
        elif persisted.outcome in {"duplicate_email_id", "duplicate_content_hash"}:
            summary.duplicates += 1
        elif (
            persisted.outcome == "non_subscription" or extraction.email_type in NO_ITEM_EMAIL_TYPES
        ):
            summary.non_subscription += 1
        else:
            summary.persisted += 1

    session.commit()
    return summary
