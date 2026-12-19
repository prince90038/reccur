"""Baseline extractors (regex and Gemini zero-shot) for Phase 8 evaluation."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from pydantic import ValidationError

from reccur.cleaning import normalize_email
from reccur.email_source import RawEmail
from reccur.extractor import (
    ExtractionCache,
    LLMClient,
    extract_with_metadata,
    get_configured_model,
)
from reccur.schemas import EmailType, ExtractedItem, ExtractionResult, Frequency

ZERO_SHOT_PROMPT_VERSION = "baseline_zero_shot_v1"

ZERO_SHOT_SYSTEM_PROMPT = (
    "Classify this email and extract subscription billing items as JSON matching the schema."
)

_AMOUNT_CURRENCY_RE = re.compile(
    r"(?:(Rs\.?|INR)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?))|"
    r"(?:(\$)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?))|"
    r"(?:(EUR)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?))",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")

_KNOWN_MERCHANTS = (
    "Disney+ Hotstar",
    "Amazon Prime",
    "YouTube Premium",
    "Apple iCloud+",
    "Apple Music",
    "Adobe Creative Cloud",
    "ChatGPT Plus",
    "Swiggy One",
    "Zomato Gold",
    "Airtel Xstream",
    "GitHub Copilot",
    "Google One",
    "JioCinema",
    "JioFiber",
    "Netflix",
    "Spotify",
    "Notion",
    "Linear",
    "Hotstar",
)


def _parse_amount_currency(text: str) -> tuple[Decimal | None, str | None]:
    match = _AMOUNT_CURRENCY_RE.search(text)
    if not match:
        return None, None
    if match.group(1):
        raw_amt, currency = match.group(2), "INR"
    elif match.group(3):
        raw_amt, currency = match.group(4), "USD"
    else:
        raw_amt, currency = match.group(6), "EUR"
    try:
        amount = Decimal(raw_amt.replace(",", ""))
    except InvalidOperation:
        return None, None
    return (amount if amount > 0 else None), currency


def _detect_merchant(text: str) -> str | None:
    lower = text.lower()
    for name in _KNOWN_MERCHANTS:
        if name.lower() in lower:
            return name
    return None


def _detect_frequency(text: str) -> Frequency:
    lower = text.lower()
    if "yearly" in lower or "annual" in lower:
        return Frequency.YEARLY
    if "quarterly" in lower or "3 months" in lower:
        return Frequency.QUARTERLY
    if "monthly" in lower or "/month" in lower or "/mo" in lower:
        return Frequency.MONTHLY
    if "weekly" in lower:
        return Frequency.WEEKLY
    return Frequency.UNKNOWN


def _detect_email_type(text: str) -> EmailType:
    lower = text.lower()
    if any(k in lower for k in ("otp", "atm cash withdrawal", "salary credited", "has shipped")):
        return EmailType.OTHER
    if any(k in lower for k in ("promo", "flash sale", "black friday", "save 40%", "discount")):
        return EmailType.PROMO
    if "refund" in lower:
        return EmailType.REFUND
    if "cancel" in lower:
        return EmailType.CANCELLATION
    if "payment failed" in lower or "declined" in lower:
        return EmailType.PAYMENT_FAILED
    if "price update" in lower or "rate change" in lower:
        return EmailType.PRICE_CHANGE
    if "trial" in lower:
        return EmailType.TRIAL_ENDING
    if "renews on" in lower or "auto-renewal" in lower or "renewal reminder" in lower:
        return EmailType.RENEWAL_REMINDER
    if any(k in lower for k in ("receipt", "invoice", "amount charged", "total paid", "debited")):
        return EmailType.RECEIPT
    return EmailType.OTHER


def regex_extract(email: RawEmail) -> ExtractionResult:
    """Simple rule-based regex baseline (zero LLM calls, single-item only)."""
    normalized = normalize_email(email)
    text = f"{email.subject}\n{normalized.clean_text}"
    email_type = _detect_email_type(text)
    if email_type in {EmailType.PROMO, EmailType.OTHER}:
        return ExtractionResult(email_type=email_type, items=[])

    merchant = _detect_merchant(text)
    amount, currency = _parse_amount_currency(text)
    dates = _ISO_DATE_RE.findall(text)
    event_date = dates[0] if dates else None
    next_renewal = dates[1] if len(dates) > 1 else None
    frequency = _detect_frequency(text)

    if merchant is None:
        return ExtractionResult(email_type=EmailType.OTHER, items=[])

    try:
        item = ExtractedItem(
            merchant=merchant,
            amount=amount,
            currency=currency,
            frequency=frequency,
            event_date=event_date,
            next_renewal_date=next_renewal,
            confidence=0.6,
        )
        return ExtractionResult(email_type=email_type, items=[item])
    except ValidationError:
        return ExtractionResult(email_type=EmailType.OTHER, items=[])


def zero_shot_extract(
    email: RawEmail,
    *,
    cache: ExtractionCache | None = None,
    client: LLMClient | None = None,
    model: str | None = None,
) -> tuple[ExtractionResult | None, bool, float, dict[str, int] | None, bool]:
    """Run Gemini zero-shot baseline (no retry loop, no plausibility check, separate cache key).

    Returns (result_or_none, from_cache, latency_ms, usage, validation_failed).
    """
    normalized = normalize_email(email)
    resolved_model = model or get_configured_model()
    try:
        outcome = extract_with_metadata(
            normalized.clean_text,
            content_hash=normalized.content_hash,
            prompt_version=ZERO_SHOT_PROMPT_VERSION,
            system_prompt=ZERO_SHOT_SYSTEM_PROMPT,
            model=resolved_model,
            cache=cache,
            client=client,
        )
        return outcome.result, outcome.from_cache, outcome.latency_ms, outcome.usage, False
    except ValidationError:
        return None, False, 0.0, None, True
