"""Unit tests for Pydantic extraction schemas and validation rules."""

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from reccur.schemas import EmailType, EventType, ExtractedItem, ExtractionResult, Frequency


def _make_item(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "merchant": "Hotstar",
        "plan_name": "Super",
        "account_hint": "****1234",
        "amount": Decimal("299.00"),
        "currency": "INR",
        "frequency": Frequency.YEARLY,
        "event_date": date(2026, 12, 1),
        "next_renewal_date": date(2027, 12, 1),
        "confidence": 0.95,
    }
    base.update(overrides)
    return base


def test_enums_expose_expected_values() -> None:
    assert EmailType.RECEIPT == "receipt"
    assert EmailType.PRICE_CHANGE == "price_change"
    assert Frequency.MONTHLY == "monthly"
    assert Frequency.UNKNOWN == "unknown"
    assert {e.value for e in EventType} == {"charge", "refund", "failed", "adjustment"}


def test_valid_single_item_receipt() -> None:
    result = ExtractionResult(
        email_type=EmailType.RECEIPT,
        items=[ExtractedItem(**_make_item())],
    )
    assert result.is_multi_item is False
    assert result.items[0].amount == Decimal("299.00")
    assert isinstance(result.items[0].amount, Decimal)
    assert result.items[0].currency == "INR"


def test_valid_string_amount_parses_to_decimal() -> None:
    item = ExtractedItem(**_make_item(amount="149.99"))
    assert item.amount == Decimal("149.99")
    assert isinstance(item.amount, Decimal)


def test_valid_multi_item_receipt_flagged() -> None:
    result = ExtractionResult(
        email_type=EmailType.RECEIPT,
        items=[
            ExtractedItem(**_make_item(merchant="Apple", plan_name="iCloud+", amount="75.00")),
            ExtractedItem(**_make_item(merchant="Apple", plan_name="Apple Music", amount="99.00")),
        ],
    )
    assert result.is_multi_item is True
    assert len(result.items) == 2


@pytest.mark.parametrize("email_type", [EmailType.PROMO, EmailType.OTHER])
def test_promo_and_other_allow_empty_items(email_type: EmailType) -> None:
    result = ExtractionResult(email_type=email_type, items=[])
    assert result.items == []
    assert result.is_multi_item is False


@pytest.mark.parametrize("email_type", [EmailType.PROMO, EmailType.OTHER])
def test_promo_and_other_reject_items(email_type: EmailType) -> None:
    with pytest.raises(ValidationError, match="must not contain any items"):
        ExtractionResult(
            email_type=email_type,
            items=[ExtractedItem(**_make_item())],
        )


@pytest.mark.parametrize("email_type", [EmailType.CANCELLATION, EmailType.TRIAL_ENDING])
def test_cancellation_and_trial_ending_allow_missing_amount(email_type: EmailType) -> None:
    result = ExtractionResult(
        email_type=email_type,
        items=[ExtractedItem(**_make_item(amount=None, currency=None))],
    )
    assert result.items[0].amount is None
    assert result.items[0].currency is None


@pytest.mark.parametrize(
    "email_type",
    [
        EmailType.RECEIPT,
        EmailType.RENEWAL_REMINDER,
        EmailType.PAYMENT_FAILED,
        EmailType.REFUND,
        EmailType.PRICE_CHANGE,
        EmailType.CANCELLATION,
        EmailType.TRIAL_ENDING,
    ],
)
def test_lifecycle_emails_reject_empty_items(email_type: EmailType) -> None:
    with pytest.raises(ValidationError, match="must contain at least one item"):
        ExtractionResult(email_type=email_type, items=[])


@pytest.mark.parametrize(
    "email_type",
    [
        EmailType.RECEIPT,
        EmailType.RENEWAL_REMINDER,
        EmailType.PAYMENT_FAILED,
        EmailType.REFUND,
        EmailType.PRICE_CHANGE,
    ],
)
def test_charge_related_emails_require_amount(email_type: EmailType) -> None:
    with pytest.raises(ValidationError, match="must include an amount"):
        ExtractionResult(
            email_type=email_type,
            items=[ExtractedItem(**_make_item(amount=None, currency=None))],
        )


def test_refund_uses_positive_amount() -> None:
    result = ExtractionResult(
        email_type=EmailType.REFUND,
        items=[ExtractedItem(**_make_item(amount=Decimal("499.00")))],
    )
    assert result.items[0].amount == Decimal("499.00")


@pytest.mark.parametrize(
    "bad_amount",
    [Decimal("0"), Decimal("-1"), Decimal("-199.99"), Decimal("NaN"), Decimal("Infinity")],
)
def test_non_positive_or_non_finite_amount_rejected(bad_amount: Decimal) -> None:
    with pytest.raises(ValidationError):
        ExtractedItem(**_make_item(amount=bad_amount))


def test_amount_without_currency_rejected() -> None:
    with pytest.raises(ValidationError, match="currency is required"):
        ExtractedItem(**_make_item(amount=Decimal("100.00"), currency=None))


@pytest.mark.parametrize("bad_currency", ["", "US", "USDD", "usd", "123", "$", "RUPEES"])
def test_invalid_currency_code_rejected(bad_currency: str) -> None:
    with pytest.raises(ValidationError):
        ExtractedItem(**_make_item(currency=bad_currency))


@pytest.mark.parametrize("bad_confidence", [-0.01, 1.01, float("nan"), float("inf")])
def test_out_of_range_confidence_rejected(bad_confidence: float) -> None:
    with pytest.raises(ValidationError):
        ExtractedItem(**_make_item(confidence=bad_confidence))


@pytest.mark.parametrize("boundary_confidence", [0.0, 1.0])
def test_boundary_confidence_accepted(boundary_confidence: float) -> None:
    item = ExtractedItem(**_make_item(confidence=boundary_confidence))
    assert item.confidence == boundary_confidence


@pytest.mark.parametrize("blank_merchant", ["", "   "])
def test_blank_merchant_rejected(blank_merchant: str) -> None:
    with pytest.raises(ValidationError):
        ExtractedItem(**_make_item(merchant=blank_merchant))


def test_whitespace_normalization() -> None:
    item = ExtractedItem(**_make_item(merchant="  JioFiber  ", plan_name="   ", account_hint=""))
    assert item.merchant == "JioFiber"
    assert item.plan_name is None
    assert item.account_hint is None


def test_extra_fields_rejected() -> None:
    with pytest.raises(ValidationError):
        ExtractedItem(**_make_item(unexpected_field="boom"))
