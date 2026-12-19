"""Small PostgreSQL repository functions for idempotent inserts and upserts."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from reccur.db.models import (
    Payment,
    ProcessedEmail,
    ReviewQueueItem,
    Subscription,
    SubscriptionEvent,
)


def upsert_subscription(
    session: Session,
    *,
    merchant: str,
    display_name: str,
    currency: str,
    first_seen: date,
    plan_name: str | None = None,
    account_hint: str | None = None,
    amount: Decimal | None = None,
    frequency: str = "unknown",
    status: str = "active",
    last_charge_date: date | None = None,
    next_renewal_date: date | None = None,
) -> Subscription:
    """Insert a subscription or update the existing row matching its NULL-safe identity key."""
    stmt = pg_insert(Subscription).values(
        merchant=merchant,
        display_name=display_name,
        plan_name=plan_name,
        account_hint=account_hint,
        currency=currency,
        amount=amount,
        frequency=frequency,
        status=status,
        first_seen=first_seen,
        last_charge_date=last_charge_date,
        next_renewal_date=next_renewal_date,
    )
    stmt = stmt.on_conflict_do_update(
        constraint="uq_subscriptions_identity",
        set_={
            "display_name": stmt.excluded.display_name,
            "amount": stmt.excluded.amount,
            "frequency": stmt.excluded.frequency,
            "status": stmt.excluded.status,
            "last_charge_date": stmt.excluded.last_charge_date,
            "next_renewal_date": stmt.excluded.next_renewal_date,
        },
    ).returning(Subscription)
    return session.execute(stmt, execution_options={"populate_existing": True}).scalar_one()


def insert_payment(
    session: Session,
    *,
    subscription_id: int,
    event_type: str,
    amount: Decimal,
    currency: str,
    occurred_on: date,
    source_email_id: str,
    item_index: int = 0,
) -> Payment | None:
    """Insert a payment idempotently on (source_email_id, item_index).

    Returns the inserted Payment row, or None if that email item was already recorded.
    """
    stmt = (
        pg_insert(Payment)
        .values(
            subscription_id=subscription_id,
            event_type=event_type,
            amount=amount,
            currency=currency,
            occurred_on=occurred_on,
            source_email_id=source_email_id,
            item_index=item_index,
        )
        .on_conflict_do_nothing(constraint="uq_payments_email_item")
        .returning(Payment)
    )
    return session.execute(stmt).scalar_one_or_none()


def insert_subscription_event(
    session: Session,
    *,
    subscription_id: int,
    event_type: str,
    occurred_on: date,
    source_email_id: str,
    old_amount: Decimal | None = None,
    new_amount: Decimal | None = None,
) -> SubscriptionEvent:
    """Insert a subscription lifecycle or price-change audit event."""
    event = SubscriptionEvent(
        subscription_id=subscription_id,
        event_type=event_type,
        old_amount=old_amount,
        new_amount=new_amount,
        occurred_on=occurred_on,
        source_email_id=source_email_id,
    )
    session.add(event)
    session.flush()
    return event


def upsert_processed_email(
    session: Session,
    *,
    email_id: str,
    content_hash: str,
    pipeline_version: str,
    classification: str,
    outcome: str,
    error_message: str | None = None,
    processed_at: datetime | None = None,
) -> ProcessedEmail:
    """Record or update a processed email entry keyed on email_id."""
    timestamp = processed_at or datetime.now(UTC)
    stmt = pg_insert(ProcessedEmail).values(
        email_id=email_id,
        content_hash=content_hash,
        pipeline_version=pipeline_version,
        processed_at=timestamp,
        classification=classification,
        outcome=outcome,
        error_message=error_message,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[ProcessedEmail.email_id],
        set_={
            "content_hash": stmt.excluded.content_hash,
            "pipeline_version": stmt.excluded.pipeline_version,
            "processed_at": stmt.excluded.processed_at,
            "classification": stmt.excluded.classification,
            "outcome": stmt.excluded.outcome,
            "error_message": stmt.excluded.error_message,
        },
    ).returning(ProcessedEmail)
    return session.execute(stmt, execution_options={"populate_existing": True}).scalar_one()


def enqueue_review_item(
    session: Session,
    *,
    email_id: str,
    extracted_json: list[dict[str, Any]],
    reason: str,
) -> ReviewQueueItem:
    """Insert a review queue row once per email_id; return existing row on conflict."""
    stmt = (
        pg_insert(ReviewQueueItem)
        .values(
            email_id=email_id,
            extracted_json=extracted_json,
            reason=reason,
        )
        .on_conflict_do_nothing(constraint="uq_review_queue_email_id")
        .returning(ReviewQueueItem)
    )
    inserted = session.execute(stmt).scalar_one_or_none()
    if inserted is not None:
        return inserted
    return session.execute(
        select(ReviewQueueItem).where(ReviewQueueItem.email_id == email_id)
    ).scalar_one()
