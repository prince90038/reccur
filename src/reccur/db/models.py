"""SQLAlchemy ORM models for Reccur's five PostgreSQL tables."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base for all Reccur ORM models."""


class Subscription(Base):
    """Tracked recurring subscription keyed uniquely including NULL hints."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint(
            "merchant",
            "currency",
            "plan_name",
            "account_hint",
            name="uq_subscriptions_identity",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("amount IS NULL OR amount > 0", name="ck_subscriptions_amount_positive"),
        CheckConstraint("char_length(currency) = 3", name="ck_subscriptions_currency_len"),
        CheckConstraint(
            "frequency IN ('weekly', 'monthly', 'quarterly', 'yearly', 'one_time', 'unknown')",
            name="ck_subscriptions_frequency",
        ),
        CheckConstraint(
            "status IN ('active', 'cancelled', 'stale')",
            name="ck_subscriptions_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    merchant: Mapped[str] = mapped_column(String(200), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    plan_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    account_hint: Mapped[str | None] = mapped_column(String(100), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    frequency: Mapped[str] = mapped_column(String(20), nullable=False, server_default="unknown")
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="active")
    first_seen: Mapped[date] = mapped_column(Date, nullable=False)
    last_charge_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_renewal_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    payments: Mapped[list["Payment"]] = relationship(
        back_populates="subscription",
        cascade="all, delete-orphan",
    )
    events: Mapped[list["SubscriptionEvent"]] = relationship(
        back_populates="subscription",
        cascade="all, delete-orphan",
    )


class Payment(Base):
    """Individual charge, refund, failed attempt, or adjustment for a subscription."""

    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("source_email_id", "item_index", name="uq_payments_email_item"),
        CheckConstraint("amount > 0", name="ck_payments_amount_positive"),
        CheckConstraint("item_index >= 0", name="ck_payments_item_index_non_negative"),
        CheckConstraint("char_length(currency) = 3", name="ck_payments_currency_len"),
        CheckConstraint(
            "event_type IN ('charge', 'refund', 'failed', 'adjustment')",
            name="ck_payments_event_type",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subscription_id: Mapped[int] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(20), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    occurred_on: Mapped[date] = mapped_column(Date, nullable=False)
    source_email_id: Mapped[str] = mapped_column(String(255), nullable=False)
    item_index: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    subscription: Mapped[Subscription] = relationship(back_populates="payments")


class SubscriptionEvent(Base):
    """Audit trail and price history for a subscription."""

    __tablename__ = "subscription_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('price_change', 'trial_ending', 'cancellation', 'renewal_reminder')",
            name="ck_subscription_events_type",
        ),
        CheckConstraint(
            "old_amount IS NULL OR old_amount > 0",
            name="ck_subscription_events_old_amount_positive",
        ),
        CheckConstraint(
            "new_amount IS NULL OR new_amount > 0",
            name="ck_subscription_events_new_amount_positive",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subscription_id: Mapped[int] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(30), nullable=False)
    old_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    new_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    occurred_on: Mapped[date] = mapped_column(Date, nullable=False)
    source_email_id: Mapped[str] = mapped_column(String(255), nullable=False)

    subscription: Mapped[Subscription] = relationship(back_populates="events")


class ProcessedEmail(Base):
    """Tracks every processed email for idempotency and reprocessing."""

    __tablename__ = "processed_emails"

    email_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    pipeline_version: Mapped[str] = mapped_column(String(64), nullable=False)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    classification: Mapped[str] = mapped_column(String(40), nullable=False)
    outcome: Mapped[str] = mapped_column(String(40), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class ReviewQueueItem(Base):
    """Emails routed for human review (low confidence, failed validation, multi-item)."""

    __tablename__ = "review_queue"
    __table_args__ = (
        UniqueConstraint("email_id", name="uq_review_queue_email_id"),
        CheckConstraint(
            "reason IN ('low_confidence', 'validation_failed', 'multi_item_receipt')",
            name="ck_review_queue_reason",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email_id: Mapped[str] = mapped_column(String(255), nullable=False)
    extracted_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str] = mapped_column(String(40), nullable=False)
    resolved: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    resolved_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
