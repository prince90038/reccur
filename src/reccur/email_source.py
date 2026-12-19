"""EmailSource protocol, raw email model, ground-truth format, and FileEmailSource."""

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol, Self, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from reccur.schemas import (
    NO_ITEM_EMAIL_TYPES,
    OPTIONAL_AMOUNT_EMAIL_TYPES,
    EmailType,
    Frequency,
)


class RawEmail(BaseModel):
    """Source-agnostic representation of an email entering the pipeline."""

    model_config = ConfigDict(extra="forbid")

    email_id: str = Field(min_length=1)
    sender: str = Field(min_length=1)
    subject: str
    body: str
    received_at: datetime
    is_html: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class GroundTruthItem(BaseModel):
    """Expected subscription or payment item in a ground-truth label."""

    model_config = ConfigDict(extra="forbid")

    merchant: str = Field(min_length=1)
    plan_name: str | None = None
    account_hint: str | None = None
    amount: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    currency: str | None = Field(default=None, min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")
    frequency: Frequency = Frequency.UNKNOWN
    event_date: date | None = None
    next_renewal_date: date | None = None

    @field_validator("merchant")
    @classmethod
    def _strip_merchant(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("merchant must not be blank")
        return stripped

    @model_validator(mode="after")
    def _require_currency_when_amount_present(self) -> Self:
        if self.amount is not None and self.currency is None:
            raise ValueError("currency is required when amount is provided")
        return self


class GroundTruthRecord(BaseModel):
    """One labeled email entry stored in labels.jsonl."""

    model_config = ConfigDict(extra="forbid")

    email_id: str = Field(min_length=1)
    email_type: EmailType
    expected_items: list[GroundTruthItem] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_items_for_email_type(self) -> Self:
        if self.email_type in NO_ITEM_EMAIL_TYPES:
            if self.expected_items:
                raise ValueError(
                    f"{self.email_type.value} ground truth must not contain expected_items"
                )
            return self

        if not self.expected_items:
            raise ValueError(
                f"{self.email_type.value} ground truth must contain at least one expected item"
            )

        if self.email_type not in OPTIONAL_AMOUNT_EMAIL_TYPES:
            for index, item in enumerate(self.expected_items):
                if item.amount is None:
                    raise ValueError(
                        f"expected item {index} must include an amount "
                        f"for {self.email_type.value} ground truth"
                    )
        return self


@runtime_checkable
class EmailSource(Protocol):
    """Interface implemented by FileEmailSource and future GmailEmailSource."""

    def fetch_emails(self, *, limit: int | None = None) -> list[RawEmail]:
        """Return emails from the source, optionally capped at limit."""
        ...


class FileEmailSource:
    """Reads RawEmail records from a split directory containing emails.jsonl."""

    def __init__(self, split_dir: str | Path) -> None:
        self.split_dir = Path(split_dir)
        self.emails_path = self.split_dir / "emails.jsonl"
        self.labels_path = self.split_dir / "labels.jsonl"
        if not self.emails_path.is_file():
            raise FileNotFoundError(f"Email dataset file not found: {self.emails_path}")

    def fetch_emails(self, *, limit: int | None = None) -> list[RawEmail]:
        """Load emails from emails.jsonl, optionally capped at limit."""
        if limit is not None and limit < 0:
            raise ValueError("limit must be non-negative")
        if limit == 0:
            return []
        emails: list[RawEmail] = []
        with self.emails_path.open("r", encoding="utf-8") as handle:
            for line_no, raw_line in enumerate(handle, start=1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    emails.append(RawEmail.model_validate_json(line))
                except Exception as exc:
                    raise ValueError(f"Invalid email JSON on line {line_no}: {exc}") from exc
                if limit is not None and len(emails) >= limit:
                    break
        return emails

    def load_labels(self) -> list[GroundTruthRecord]:
        """Load ground-truth labels from labels.jsonl."""
        if not self.labels_path.is_file():
            raise FileNotFoundError(f"Label file not found: {self.labels_path}")
        records: list[GroundTruthRecord] = []
        with self.labels_path.open("r", encoding="utf-8") as handle:
            for line_no, raw_line in enumerate(handle, start=1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    records.append(GroundTruthRecord.model_validate_json(line))
                except Exception as exc:
                    raise ValueError(f"Invalid label JSON on line {line_no}: {exc}") from exc
        return records
