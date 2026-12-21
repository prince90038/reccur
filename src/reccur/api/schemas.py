"""Pydantic request and response models for the FastAPI HTTP layer."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from reccur.schemas import EmailType, ExtractedItem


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
    reset_existing: bool = False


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


class ReviewQueueItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email_id: str
    extracted_json: list[dict[str, Any]]
    reason: str
    resolved: bool
    resolved_by: str | None
    created_at: datetime
    resolved_at: datetime | None


class ReviewActionRequest(BaseModel):
    resolved_by: str = Field(default="human", min_length=1, max_length=100)


class ReviewEditRequest(ReviewActionRequest):
    email_type: EmailType = EmailType.RECEIPT
    items: list[ExtractedItem] = Field(min_length=1)


class ResolveReviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    review_id: int
    email_id: str
    action: str
    resolved: bool
    resolved_by: str
    items_persisted: int
    payments_inserted: int
    events_inserted: int


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    as_of: date | None = None


class ChatToolCallResponse(BaseModel):
    name: str
    args: dict[str, Any]
    result: Any


class ChatResponse(BaseModel):
    answer: str
    tool_calls: list[ChatToolCallResponse]
    ungrounded_numbers: list[str]


class InsightHighlightResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    level: Literal["info", "warn", "alert"]
    category: str
    title: str
    detail: str
    action_type: str | None = None
    action_target: str | None = None


class InsightsResponse(BaseModel):
    as_of: str
    snapshot_hash: str
    highlights: list[InsightHighlightResponse]
    facts: dict[str, Any]


class AiInsightsRequest(BaseModel):
    as_of: date | None = None
    force_refresh: bool = False


class AiInsightsResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    summary: str
    bullets: list[str]
    ungrounded_numbers: list[str]
    snapshot_hash: str
    cached: bool
    generated_at: str
