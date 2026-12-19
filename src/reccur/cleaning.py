"""Deterministic email normalization, redaction, and pre-filtering before LLM calls."""

from __future__ import annotations

import hashlib
import html
import re
from html.parser import HTMLParser

from pydantic import BaseModel, ConfigDict

from reccur.email_source import RawEmail

_IGNORED_HTML_TAGS = frozenset({"style", "script", "head"})
_BLOCK_HTML_TAGS = frozenset({"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6"})

_CARD_FULL_RE = re.compile(r"\b(?:\d[ -]?){12,18}(\d{4})\b")
_CARD_PARTIAL_RE = re.compile(r"\b\d{4}[ -](?:[X*]{4}|XXXX)[ -](?:[X*]{4}|XXXX)[ -](\d{4})\b", re.I)
_ACCOUNT_NUM_RE = re.compile(
    r"(\baccount\s*(?:number|no\.?|#)\s*[:#]?\s*)\d{6,}",
    re.IGNORECASE,
)
_OTP_RE = re.compile(
    r"(\b(?:otp|one[ -]time[ -]password)\b.{0,24}?)\b\d{4,8}\b",
    re.IGNORECASE,
)
_UPI_VPA_RE = re.compile(
    r"\b[a-zA-Z0-9._+-]+@(?:okaxis|okhdfcbank|okicici|oksbi|ybl|paytm|upi|apl|ibl|axl)\b",
    re.IGNORECASE,
)
_LONG_DIGITS_RE = re.compile(r"\b\d{9,}\b")
_REPLY_HEADER_RE = re.compile(r"\nOn .{5,120} wrote:\n", re.IGNORECASE)
_SPACE_RE = re.compile(r"[ \t\xa0]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")

# Strong billing signals that override any negative pre-filter rule (safety-first:
# false negatives are much costlier than false positives).
_STRONG_BILLING_RE = re.compile(
    r"\b("
    r"amount charged|total paid|payment receipt|invoice|upi autopay|autopay mandate|"
    r"auto[- ]?debit|mandate|renew(?:s|ed|al|ing)?|payment failed|was declined|"
    r"refund(?:ed| processed| confirmation)?|has been cancelled|cancellation confirmed|"
    r"turned off effective|free trial|trial expiring|price of your|rate change|"
    r"price update|will be billed|upcoming charge|upcoming auto[- ]renewal"
    r")\b",
    re.IGNORECASE,
)

_NEGATIVE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("otp_alert", re.compile(r"\b(?:one[ -]time[ -]password|\botp\b)", re.IGNORECASE)),
    (
        "atm_withdrawal",
        re.compile(r"\b(?:atm cash withdrawal|withdrawn from atm|cash withdrawal)\b", re.I),
    ),
    (
        "credit_alert",
        re.compile(r"\b(?:salary credited|neft credit|credited to .* account)\b", re.IGNORECASE),
    ),
    (
        "one_time_order",
        re.compile(r"\b(?:one[- ]time .*order|has shipped|order delivered)\b", re.IGNORECASE),
    ),
    (
        "newsletter",
        re.compile(r"\b(?:weekly .* digest|newsletter)\b", re.IGNORECASE),
    ),
    (
        "marketing_promo",
        re.compile(
            r"\b(?:black friday|flash sale|limited[- ]time (?:offer|promo)|"
            r"no charge has been made|promotional message|not a billing receipt|"
            r"unsubscribe from promotions|offer expires)\b",
            re.IGNORECASE,
        ),
    ),
)

_NEGATIVE_SENDER_TOKENS = ("digest@", "newsletter@")


class NormalizedEmail(BaseModel):
    """Cleaned, redacted email ready for pre-filtering and LLM extraction."""

    model_config = ConfigDict(extra="forbid")

    email_id: str
    sender: str
    subject: str
    clean_text: str
    content_hash: str


class FilterDecision(BaseModel):
    """Decision returned by the deterministic pre-filter."""

    model_config = ConfigDict(extra="forbid")

    keep: bool
    reason: str


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in _IGNORED_HTML_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and lower == "br":
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _IGNORED_HTML_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and lower in _BLOCK_HTML_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(f"&#{name};")

    def get_text(self) -> str:
        return html.unescape("".join(self._parts))


def strip_html(text: str) -> str:
    """Strip HTML tags/styles/scripts, decode entities, and normalize whitespace."""
    if "<" in text and ">" in text:
        parser = _HTMLTextExtractor()
        parser.feed(text)
        parser.close()
        text = parser.get_text()
    else:
        text = html.unescape(text)

    lines = [_SPACE_RE.sub(" ", line).strip() for line in text.replace("\r\n", "\n").splitlines()]
    joined = "\n".join(lines)
    return _MULTI_NEWLINE_RE.sub("\n\n", joined).strip()


def truncate_thread(text: str, *, max_chars: int = 4000) -> str:
    """Remove quoted replies while preserving forwarded bodies, then cap length."""
    match = _REPLY_HEADER_RE.search(text)
    if match:
        text = text[: match.start()]

    kept_lines = [line for line in text.splitlines() if not line.lstrip().startswith(">")]
    cleaned = _MULTI_NEWLINE_RE.sub("\n\n", "\n".join(kept_lines)).strip()
    if len(cleaned) > max_chars:
        return cleaned[:max_chars].rstrip()
    return cleaned


def compute_content_hash(sender: str, subject: str, clean_body: str) -> str:
    """Compute a stable SHA-256 hash over normalized sender, subject, and body."""
    canonical = "\n".join(
        [
            _SPACE_RE.sub(" ", sender).strip().lower(),
            _SPACE_RE.sub(" ", subject).strip().lower(),
            _SPACE_RE.sub(" ", clean_body).strip().lower(),
        ]
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def redact(text: str) -> str:
    """Mask card numbers, account numbers, OTP codes, UPI VPAs, and long digit strings."""
    text = _CARD_PARTIAL_RE.sub(r"[CARD-****\1]", text)
    text = _CARD_FULL_RE.sub(r"[CARD-****\1]", text)
    text = _ACCOUNT_NUM_RE.sub(r"\1[ACCOUNT-REDACTED]", text)
    text = _OTP_RE.sub(r"\1[OTP-REDACTED]", text)
    text = _UPI_VPA_RE.sub("[UPI-REDACTED]", text)
    text = _LONG_DIGITS_RE.sub("[NUMBER-REDACTED]", text)
    return text


def normalize_email(email: RawEmail, *, max_chars: int = 4000) -> NormalizedEmail:
    """Normalize, truncate, redact, and hash a RawEmail before extraction."""
    clean_subject = strip_html(email.subject)
    clean_body = truncate_thread(strip_html(email.body), max_chars=max_chars)
    redacted_body = redact(clean_body)
    redacted_subject = redact(clean_subject)
    content_hash = compute_content_hash(email.sender, clean_subject, clean_body)
    received_date = email.received_at.date().isoformat()
    clean_text = (
        f"From: {email.sender}\n"
        f"Date: {received_date}\n"
        f"Subject: {redacted_subject}\n\n"
        f"{redacted_body}"
    )
    return NormalizedEmail(
        email_id=email.email_id,
        sender=email.sender.strip().lower(),
        subject=redacted_subject,
        clean_text=clean_text,
        content_hash=content_hash,
    )


def prefilter(email: NormalizedEmail) -> FilterDecision:
    """Drop high-confidence non-subscription noise while preserving billing emails."""
    haystack = f"{email.subject}\n{email.clean_text}"
    if _STRONG_BILLING_RE.search(haystack):
        return FilterDecision(keep=True, reason="billing_signal")

    if any(token in email.sender for token in _NEGATIVE_SENDER_TOKENS):
        return FilterDecision(keep=False, reason="sender_newsletter")

    for rule_name, pattern in _NEGATIVE_RULES:
        if pattern.search(haystack):
            return FilterDecision(keep=False, reason=rule_name)

    return FilterDecision(keep=True, reason="default_keep")
