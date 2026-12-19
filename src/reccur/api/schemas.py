"""Pydantic request and response models for the FastAPI HTTP layer."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class HealthResponse(BaseModel):
    status: str = "ok"


class SubscriptionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    merchant: str
    display_name: str
    plan_name: str | None
    account_hint: str | None
    currency: str
    amount: Decimal | None
    frequency: str
    status: str
    first_seen: date
    last_charge_date: date | None
    next_renewal_date: date | None


class CurrencySpendResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    currency: str
    active_subscriptions: int
    monthly_recurring: Decimal
    yearly_recurring: Decimal
    net_spend: Decimal


class SpendSummaryResponse(BaseModel):
    currencies: list[CurrencySpendResponse]


class ScanRequest(BaseModel):
    split: Literal["train", "test"] = "train"
    limit: int = Field(default=20, ge=1, le=50)
    allow_live_calls: bool = False


class ScanResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    scanned: int
    persisted: int
    review_queue: int
    filtered_out: int
    non_subscription: int
    duplicates: int
    skipped_uncached: int
    payments_inserted: int
    events_inserted: int
