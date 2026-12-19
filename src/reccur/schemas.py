"""Pydantic v2 schemas defining the contract between LLM extraction and the pipeline."""

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class EmailType(StrEnum):
    """Classification of an incoming email."""

    RECEIPT = "receipt"
    RENEWAL_REMINDER = "renewal_reminder"
    TRIAL_ENDING = "trial_ending"
    PAYMENT_FAILED = "payment_failed"
    REFUND = "refund"
    CANCELLATION = "cancellation"
    PRICE_CHANGE = "price_change"
    PROMO = "promo"
    OTHER = "other"


class Frequency(StrEnum):
    """Billing cycle frequency for a subscription."""

    WEEKLY = "weekly"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    YEARLY = "yearly"
    ONE_TIME = "one_time"
    UNKNOWN = "unknown"


class EventType(StrEnum):
    """Payment event type stored in the payments table."""

    CHARGE = "charge"
    REFUND = "refund"
    FAILED = "failed"
    ADJUSTMENT = "adjustment"


NO_ITEM_EMAIL_TYPES = frozenset({EmailType.PROMO, EmailType.OTHER})
OPTIONAL_AMOUNT_EMAIL_TYPES = frozenset({EmailType.CANCELLATION, EmailType.TRIAL_ENDING})


class ExtractedItem(BaseModel):
    """A single subscription or payment item extracted from an email."""

    model_config = ConfigDict(extra="forbid")

    merchant: str = Field(min_length=1, description="Merchant or service name.")
    plan_name: str | None = Field(default=None, description="Optional subscription plan name.")
    account_hint: str | None = Field(
        default=None,
        description="Optional plan ID or redacted last 4 digits of card/account.",
    )
    amount: Decimal | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        description="Positive monetary amount (the sign is determined by event/email type).",
    )
    currency: str | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        pattern=r"^[A-Z]{3}$",
        description="ISO 4217 three-letter uppercase currency code (e.g., INR, USD).",
    )
    frequency: Frequency = Field(default=Frequency.UNKNOWN)
    event_date: date | None = Field(default=None)
    next_renewal_date: date | None = Field(default=None)
    confidence: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)

    @field_validator("merchant")
    @classmethod
    def _strip_merchant(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("merchant must not be blank")
        return stripped

    @field_validator("plan_name", "account_hint")
    @classmethod
    def _normalize_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @model_validator(mode="after")
    def _require_currency_when_amount_present(self) -> Self:
        if self.amount is not None and self.currency is None:
            raise ValueError("currency is required when amount is provided")
        return self


class ExtractionResult(BaseModel):
    """Structured output returned by classification and extraction for one email."""

    model_config = ConfigDict(extra="forbid")

    email_type: EmailType
    items: list[ExtractedItem] = Field(default_factory=list)

    @property
    def is_multi_item(self) -> bool:
        """True when an email contains more than one extracted line item."""
        return len(self.items) > 1

    @model_validator(mode="after")
    def _validate_items_for_email_type(self) -> Self:
        if self.email_type in NO_ITEM_EMAIL_TYPES:
            if self.items:
                raise ValueError(f"{self.email_type.value} emails must not contain any items")
            return self

        if not self.items:
            raise ValueError(f"{self.email_type.value} emails must contain at least one item")

        if self.email_type not in OPTIONAL_AMOUNT_EMAIL_TYPES:
            for index, item in enumerate(self.items):
                if item.amount is None:
                    raise ValueError(
                        f"item {index} must include an amount for {self.email_type.value} emails"
                    )
        return self
