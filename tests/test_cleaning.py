"""Unit tests for email normalization, redaction, and pre-filter rules."""

from datetime import UTC, datetime
from pathlib import Path

from reccur.cleaning import (
    compute_content_hash,
    normalize_email,
    prefilter,
    redact,
    strip_html,
    truncate_thread,
)
from reccur.email_source import FileEmailSource, RawEmail
from reccur.schemas import NO_ITEM_EMAIL_TYPES

REPO_ROOT = Path(__file__).resolve().parent.parent
TRAIN_DIR = REPO_ROOT / "data" / "train"


def _raw(
    *,
    email_id: str = "t1",
    sender: str = "billing@hotstar.com",
    subject: str = "Your Disney+ Hotstar receipt",
    body: str = "Amount charged: Rs. 299.00 (INR)",
    is_html: bool = False,
) -> RawEmail:
    return RawEmail(
        email_id=email_id,
        sender=sender,
        subject=subject,
        body=body,
        received_at=datetime(2026, 5, 1, tzinfo=UTC),
        is_html=is_html,
    )


def test_strip_html_removes_tags_styles_and_decodes_entities() -> None:
    html = (
        "<!DOCTYPE html><html><head><style>body{color:#222;}</style></head>"
        "<body><h2>Receipt &amp; Summary</h2>"
        "<div class='content'>Paid &#8377;299.00&nbsp;INR<br>Plan: Super</div>"
        "<script>track()</script>"
        "<p><a href='https://track.example.com/click?id=123'>Manage</a></p>"
        "</body></html>"
    )
    cleaned = strip_html(html)
    assert "<" not in cleaned
    assert "color:#222" not in cleaned
    assert "track()" not in cleaned
    assert "Receipt & Summary" in cleaned
    assert "₹299.00 INR" in cleaned
    assert "Plan: Super" in cleaned


def test_truncate_thread_keeps_forwarded_body_and_drops_quoted_replies() -> None:
    body = (
        "FYI keeping this for my expense sheet.\n\n"
        "---------- Forwarded message ---------\n"
        "From: billing@openai.com\n"
        "Subject: Receipt\n\n"
        "Total paid: $20.00 USD\n\n"
        "> Previous thread archived.\n"
        "> Old message line 2."
    )
    result = truncate_thread(body)
    assert "Total paid: $20.00 USD" in result
    assert "Previous thread archived" not in result

    huge = "line\n" * 2000
    assert len(truncate_thread(huge, max_chars=500)) <= 500


def test_content_hash_matches_duplicates_ignoring_email_id_and_case() -> None:
    first = normalize_email(_raw(email_id="a1", sender="Billing@Hotstar.com", body="Paid  Rs. 299"))
    second = normalize_email(_raw(email_id="a2", sender="billing@hotstar.com", body="paid rs. 299"))
    assert first.content_hash == second.content_hash
    assert first.content_hash == compute_content_hash(
        "billing@hotstar.com", first.subject, "paid rs. 299"
    )


def test_redact_masks_sensitive_numbers_but_preserves_amounts_dates_and_hints() -> None:
    text = (
        "Charged Rs. 1,499.00 (INR) on 2026-04-12. "
        "Card: 4111-2222-3333-4444. "
        "Masked card: 4111-XXXX-XXXX-5592. "
        "Account number: 98765432101234. "
        "UPI Ref: 246666018951. "
        "VPA: merchant@okaxis. "
        "Hint: HDFC-4821."
    )
    masked = redact(text)

    assert "4111-2222-3333-4444" not in masked
    assert "98765432101234" not in masked
    assert "246666018951" not in masked
    assert "merchant@okaxis" not in masked
    assert "4444" in masked  # preserves last 4 hint safely
    assert "1,499.00" in masked
    assert "2026-04-12" in masked
    assert "HDFC-4821" in masked


def test_redact_masks_otp_codes() -> None:
    masked = redact("Use OTP 528779 to authorize your login.")
    assert "528779" not in masked
    assert "[OTP-REDACTED]" in masked


def test_prefilter_keeps_positives_and_drops_obvious_negatives() -> None:
    positive = normalize_email(
        _raw(
            sender="alerts@hdfcbank.net",
            subject="UPI AutoPay Executed: Rs. 299.00 to Disney+ Hotstar",
            body="Your UPI AutoPay mandate was debited for Rs. 299.00 on 2026-01-17.",
        )
    )
    assert prefilter(positive).keep is True

    otp = normalize_email(
        _raw(
            sender="noreply@hdfcbank.net",
            subject="Your One Time Password (OTP)",
            body="Use OTP 528779 to authorize your online login.",
        )
    )
    assert prefilter(otp).keep is False

    atm = normalize_email(
        _raw(
            sender="alerts@hdfcbank.net",
            subject="ATM Cash Withdrawal Alert",
            body="Rs. 5,000.00 was withdrawn from ATM using card ending 1234.",
        )
    )
    assert prefilter(atm).keep is False

    newsletter = normalize_email(
        _raw(
            sender="digest@technewsletter.dev",
            subject="Weekly Python Digest #214 — Subscribe to our podcast",
            body="Thanks for being subscribed! Click unsubscribe below.",
        )
    )
    assert prefilter(newsletter).keep is False

    promo = normalize_email(
        _raw(
            sender="offers@hotstar.com",
            subject="Save 40% when you upgrade to Annual!",
            body="Festive deal! No charge has been made. Unsubscribe from promotions anytime.",
        )
    )
    assert prefilter(promo).keep is False


def test_prefilter_keeps_100_percent_of_training_positives() -> None:
    source = FileEmailSource(TRAIN_DIR)
    emails = {e.email_id: e for e in source.fetch_emails()}
    labels = source.load_labels()

    dropped_positives: list[str] = []
    dropped_negatives = 0
    total_negatives = 0

    for label in labels:
        normalized = normalize_email(emails[label.email_id])
        decision = prefilter(normalized)
        is_negative = label.email_type in NO_ITEM_EMAIL_TYPES
        if is_negative:
            total_negatives += 1
            if not decision.keep:
                dropped_negatives += 1
        elif not decision.keep:
            dropped_positives.append(f"{label.email_id} ({label.email_type.value})")

    assert dropped_positives == [], f"Pre-filter dropped positives: {dropped_positives}"
    assert total_negatives > 0
    assert dropped_negatives / total_negatives >= 0.60
