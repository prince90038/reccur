"""Generate synthetic labelled email datasets for train and frozen test splits.

Train and test splits use separate seeds, date windows, merchant/plan assignments,
and wording templates so test evaluation measures generalization instead of
memorized phrasing.

Usage:
    uv run python scripts/generate_synthetic_data.py
    uv run python scripts/generate_synthetic_data.py --split train --count 160
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from reccur.email_source import GroundTruthItem, GroundTruthRecord, RawEmail
from reccur.schemas import EmailType, Frequency

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


@dataclass(frozen=True)
class MerchantProfile:
    merchant: str
    sender: str
    plan_name: str
    amount: Decimal
    old_amount: Decimal
    currency: str
    frequency: Frequency
    account_hint: str | None
    is_indian: bool = False
    supports_upi: bool = False


TRAIN_MERCHANTS: list[MerchantProfile] = [
    MerchantProfile(
        merchant="Disney+ Hotstar",
        sender="billing@hotstar.com",
        plan_name="Super",
        amount=Decimal("299.00"),
        old_amount=Decimal("249.00"),
        currency="INR",
        frequency=Frequency.QUARTERLY,
        account_hint="HDFC-4821",
        is_indian=True,
        supports_upi=True,
    ),
    MerchantProfile(
        merchant="JioFiber",
        sender="care@jio.com",
        plan_name="Postpaid 100Mbps",
        amount=Decimal("699.00"),
        old_amount=Decimal("599.00"),
        currency="INR",
        frequency=Frequency.MONTHLY,
        account_hint="JIO-9042",
        is_indian=True,
        supports_upi=True,
    ),
    MerchantProfile(
        merchant="Swiggy One",
        sender="orders@swiggy.in",
        plan_name="One Lite",
        amount=Decimal("149.00"),
        old_amount=Decimal("99.00"),
        currency="INR",
        frequency=Frequency.QUARTERLY,
        account_hint="UPI-3318",
        is_indian=True,
        supports_upi=True,
    ),
    MerchantProfile(
        merchant="Netflix",
        sender="info@account.netflix.com",
        plan_name="Standard",
        amount=Decimal("499.00"),
        old_amount=Decimal("399.00"),
        currency="INR",
        frequency=Frequency.MONTHLY,
        account_hint="VISA-4242",
    ),
    MerchantProfile(
        merchant="Spotify",
        sender="no-reply@spotify.com",
        plan_name="Individual",
        amount=Decimal("119.00"),
        old_amount=Decimal("99.00"),
        currency="INR",
        frequency=Frequency.MONTHLY,
        account_hint=None,
    ),
    MerchantProfile(
        merchant="Amazon Prime",
        sender="auto-confirm@amazon.in",
        plan_name="Prime Annual",
        amount=Decimal("1499.00"),
        old_amount=Decimal("999.00"),
        currency="INR",
        frequency=Frequency.YEARLY,
        account_hint="ICICI-7710",
        is_indian=True,
    ),
    MerchantProfile(
        merchant="YouTube Premium",
        sender="noreply@youtube.com",
        plan_name="Family",
        amount=Decimal("299.00"),
        old_amount=Decimal("189.00"),
        currency="INR",
        frequency=Frequency.MONTHLY,
        account_hint="MC-5519",
    ),
    MerchantProfile(
        merchant="ChatGPT Plus",
        sender="billing@openai.com",
        plan_name="Plus",
        amount=Decimal("20.00"),
        old_amount=Decimal("16.00"),
        currency="USD",
        frequency=Frequency.MONTHLY,
        account_hint="VISA-8812",
    ),
    MerchantProfile(
        merchant="Adobe Creative Cloud",
        sender="mail@email.adobe.com",
        plan_name="Photography 20GB",
        amount=Decimal("9.99"),
        old_amount=Decimal("7.99"),
        currency="USD",
        frequency=Frequency.MONTHLY,
        account_hint="AMEX-1004",
    ),
    MerchantProfile(
        merchant="Notion",
        sender="team@mail.notion.so",
        plan_name="Plus",
        amount=Decimal("10.00"),
        old_amount=Decimal("8.00"),
        currency="EUR",
        frequency=Frequency.MONTHLY,
        account_hint=None,
    ),
]

TEST_MERCHANTS: list[MerchantProfile] = [
    MerchantProfile(
        merchant="Disney+ Hotstar",
        sender="receipts@hotstar.com",
        plan_name="Premium Annual",
        amount=Decimal("1499.00"),
        old_amount=Decimal("1299.00"),
        currency="INR",
        frequency=Frequency.YEARLY,
        account_hint="UPI-6102",
        is_indian=True,
        supports_upi=True,
    ),
    MerchantProfile(
        merchant="JioCinema",
        sender="billing@jiocinema.com",
        plan_name="Premium Family",
        amount=Decimal("89.00"),
        old_amount=Decimal("59.00"),
        currency="INR",
        frequency=Frequency.MONTHLY,
        account_hint="SBI-2480",
        is_indian=True,
        supports_upi=True,
    ),
    MerchantProfile(
        merchant="Zomato Gold",
        sender="noreply@zomato.com",
        plan_name="Gold 3 Months",
        amount=Decimal("199.00"),
        old_amount=Decimal("149.00"),
        currency="INR",
        frequency=Frequency.QUARTERLY,
        account_hint="UPI-7803",
        is_indian=True,
        supports_upi=True,
    ),
    MerchantProfile(
        merchant="Airtel Xstream",
        sender="ebill@airtel.in",
        plan_name="Play Annual",
        amount=Decimal("1499.00"),
        old_amount=Decimal("1299.00"),
        currency="INR",
        frequency=Frequency.YEARLY,
        account_hint="AIR-3391",
        is_indian=True,
        supports_upi=True,
    ),
    MerchantProfile(
        merchant="Netflix",
        sender="billing@members.netflix.com",
        plan_name="Mobile",
        amount=Decimal("149.00"),
        old_amount=Decimal("119.00"),
        currency="INR",
        frequency=Frequency.MONTHLY,
        account_hint="AXIS-9120",
    ),
    MerchantProfile(
        merchant="Google One",
        sender="googleplay-noreply@google.com",
        plan_name="200 GB",
        amount=Decimal("210.00"),
        old_amount=Decimal("160.00"),
        currency="INR",
        frequency=Frequency.MONTHLY,
        account_hint="HDFC-5504",
    ),
    MerchantProfile(
        merchant="GitHub Copilot",
        sender="noreply@github.com",
        plan_name="Pro",
        amount=Decimal("10.00"),
        old_amount=Decimal("8.00"),
        currency="USD",
        frequency=Frequency.MONTHLY,
        account_hint="VISA-6621",
    ),
    MerchantProfile(
        merchant="Apple iCloud+",
        sender="no_reply@email.apple.com",
        plan_name="2TB",
        amount=Decimal("749.00"),
        old_amount=Decimal("649.00"),
        currency="INR",
        frequency=Frequency.MONTHLY,
        account_hint=None,
    ),
    MerchantProfile(
        merchant="Spotify",
        sender="receipts@spotify.com",
        plan_name="Duo",
        amount=Decimal("149.00"),
        old_amount=Decimal("129.00"),
        currency="INR",
        frequency=Frequency.MONTHLY,
        account_hint="ICICI-3019",
    ),
    MerchantProfile(
        merchant="Linear",
        sender="invoices@linear.app",
        plan_name="Standard",
        amount=Decimal("12.00"),
        old_amount=Decimal("10.00"),
        currency="USD",
        frequency=Frequency.MONTHLY,
        account_hint=None,
    ),
]

SPLIT_CONFIG: dict[str, dict[str, Any]] = {
    "train": {
        "seed": 20261201,
        "start_date": date(2026, 1, 1),
        "end_date": date(2026, 8, 31),
        "default_count": 160,
        "frozen": False,
        "merchants": TRAIN_MERCHANTS,
    },
    "test": {
        "seed": 20269907,
        "start_date": date(2026, 9, 1),
        "end_date": date(2026, 12, 15),
        "default_count": 80,
        "frozen": True,
        "merchants": TEST_MERCHANTS,
    },
}

TYPE_WEIGHTS: dict[EmailType, float] = {
    EmailType.RECEIPT: 0.25,
    EmailType.RENEWAL_REMINDER: 0.10,
    EmailType.TRIAL_ENDING: 0.06,
    EmailType.PAYMENT_FAILED: 0.07,
    EmailType.REFUND: 0.06,
    EmailType.CANCELLATION: 0.07,
    EmailType.PRICE_CHANGE: 0.06,
    EmailType.PROMO: 0.13,
    EmailType.OTHER: 0.20,
}

FREQUENCY_DAYS: dict[Frequency, int] = {
    Frequency.WEEKLY: 7,
    Frequency.MONTHLY: 30,
    Frequency.QUARTERLY: 90,
    Frequency.YEARLY: 365,
}


def _currency_symbol(currency: str) -> str:
    return {"INR": "Rs. ", "USD": "$", "EUR": "EUR "}.get(currency, f"{currency} ")


def _next_date(event_date: date, frequency: Frequency) -> date | None:
    days = FREQUENCY_DAYS.get(frequency)
    return event_date + timedelta(days=days) if days else None


def _wrap_html(subject: str, body: str, sender: str, rng: random.Random) -> str:
    safe_body = body.replace("&", "&amp;").replace("\n", "<br>\n")
    tracking_id = rng.randint(100000, 999999)
    domain = sender.split("@", 1)[-1]
    return (
        "<!DOCTYPE html><html><head><style>"
        "body{font-family:Arial,sans-serif;color:#222;font-size:14px}"
        ".footer{color:#777;font-size:11px;margin-top:20px}"
        "</style></head><body>"
        f'<table role="presentation" width="100%"><tr><td>'
        f"<h2>{subject}</h2>"
        f"<div class='content'>{safe_body}</div>"
        f"<p><a href='https://track.example.com/click?id={tracking_id}&amp;utm_source=email'>"
        "Manage preferences</a></p>"
        f"<div class='footer'>Sent by {domain} &nbsp;|&nbsp; "
        "Automated message, please do not reply directly.<br>"
        f"Ref: TRK-{tracking_id}</div>"
        "</td></tr></table></body></html>"
    )


def _wrap_forwarded(sender: str, subject: str, body: str, sent_on: date) -> tuple[str, str]:
    fwd_subject = f"Fwd: {subject}"
    fwd_body = (
        "FYI keeping this for my expense sheet.\n\n"
        "---------- Forwarded message ---------\n"
        f"From: {sender}\n"
        f"Date: {sent_on.isoformat()} 09:42\n"
        f"Subject: {subject}\n\n"
        f"{body}\n\n"
        "> Previous thread archived."
    )
    return fwd_subject, fwd_body


def _build_counts(total: int) -> list[EmailType]:
    counts: dict[EmailType, int] = {}
    for email_type, weight in TYPE_WEIGHTS.items():
        counts[email_type] = max(2, round(total * weight))
    # Adjust receipt count so total matches exactly.
    diff = total - sum(counts.values())
    counts[EmailType.RECEIPT] = max(1, counts[EmailType.RECEIPT] + diff)
    result: list[EmailType] = []
    for email_type, count in counts.items():
        result.extend([email_type] * count)
    return result


def _make_receipt(
    split: str,
    m: MerchantProfile,
    event_date: date,
    rng: random.Random,
) -> tuple[str, str, str, list[GroundTruthItem], list[str]]:
    sym = _currency_symbol(m.currency)
    next_renewal = _next_date(event_date, m.frequency)
    tags: list[str] = []
    sender = m.sender
    card_num = f"4111-XXXX-XXXX-{rng.randint(1000, 9999)}"
    raw_txn = f"{rng.randint(100000000000, 999999999999)}"
    hint = m.account_hint

    # Occasional UPI autopay bank mandate alert for Indian services.
    if m.supports_upi and rng.random() < 0.4:
        bank = "HDFC Bank" if split == "train" else "ICICI Bank"
        sender = "alerts@hdfcbank.net" if split == "train" else "estatement@icicibank.com"
        tags.append("upi_autopay")
        if split == "train":
            subject = f"UPI AutoPay Executed: {sym}{m.amount} to {m.merchant}"
            body = (
                f"Dear Customer,\n"
                f"Your UPI AutoPay mandate towards {m.merchant} ({m.plan_name}) "
                f"was debited for {sym}{m.amount} ({m.currency}) on {event_date.isoformat()}.\n"
                f"Cycle: {m.frequency.value}. Next debit scheduled: {next_renewal}.\n"
                f"Account: {hint or 'N/A'} | UPI Ref: {raw_txn}.\n"
                f"Merchant VPA: {m.merchant.lower().replace(' ', '')}@okaxis"
            )
        else:
            subject = f"{bank}: Mandate debit of {sym}{m.amount} ({m.merchant})"
            body = (
                f"Alert: An amount of {sym}{m.amount} [{m.currency}] has been auto-debited "
                f"for your recurring {m.frequency.value} mandate with "
                f"{m.merchant} - {m.plan_name}.\n"
                f"Txn Date: {event_date.isoformat()} | Upcoming debit: {next_renewal}\n"
                f"Mandate Account: {hint or 'on file'} | UMRN: HDFC{raw_txn[:8]}\n"
                f"If unauthorized, call 1800-000-0000."
            )
    elif split == "train":
        subject = f"Your {m.merchant} payment receipt - {event_date.isoformat()}"
        body = (
            f"Hi there,\n"
            f"Thank you for renewing {m.merchant} ({m.plan_name}).\n"
            f"Amount charged: {sym}{m.amount} ({m.currency})\n"
            f"Billing frequency: {m.frequency.value}\n"
            f"Payment date: {event_date.isoformat()}\n"
            f"Next renewal date: {next_renewal}\n"
            f"Payment method: Card {card_num}\n"
            f"Account hint: {hint or 'N/A'}\n"
            f"Invoice #{raw_txn}"
        )
    else:
        subject = f"Invoice confirmed: {m.merchant} {m.plan_name}"
        body = (
            f"Hello,\n"
            f"We received your {m.frequency.value} subscription payment for {m.merchant}.\n"
            f"Plan: {m.plan_name}\n"
            f"Total paid: {sym}{m.amount} {m.currency}\n"
            f"Charged on: {event_date.isoformat()}\n"
            f"Renews on: {next_renewal}\n"
            f"Billed to account {hint or 'default'} (card {card_num}).\n"
            f"Order reference: INV-{raw_txn}"
        )

    item = GroundTruthItem(
        merchant=m.merchant,
        plan_name=m.plan_name,
        account_hint=hint,
        amount=m.amount,
        currency=m.currency,
        frequency=m.frequency,
        event_date=event_date,
        next_renewal_date=next_renewal,
    )
    return sender, subject, body, [item], tags


def _make_multi_item_receipt(
    split: str,
    event_date: date,
    rng: random.Random,
) -> tuple[str, str, str, list[GroundTruthItem], list[str]]:
    next_renewal = event_date + timedelta(days=30)
    inv = rng.randint(100000, 999999)
    if split == "train":
        sender = "no_reply@email.apple.com"
        subject = f"Your receipt from Apple (#AP-{inv})"
        body = (
            f"Apple Services Receipt - Date: {event_date.isoformat()}\n"
            f"1. iCloud+ (50GB) - Monthly - Rs. 75.00 (INR)\n"
            f"2. Apple Music (Individual) - Monthly - Rs. 99.00 (INR)\n"
            f"Total billed: Rs. 174.00 INR\n"
            f"Next renewal: {next_renewal.isoformat()}\n"
            f"Billed to VISA-4242"
        )
        items = [
            GroundTruthItem(
                merchant="Apple iCloud+",
                plan_name="50GB",
                account_hint="VISA-4242",
                amount=Decimal("75.00"),
                currency="INR",
                frequency=Frequency.MONTHLY,
                event_date=event_date,
                next_renewal_date=next_renewal,
            ),
            GroundTruthItem(
                merchant="Apple Music",
                plan_name="Individual",
                account_hint="VISA-4242",
                amount=Decimal("99.00"),
                currency="INR",
                frequency=Frequency.MONTHLY,
                event_date=event_date,
                next_renewal_date=next_renewal,
            ),
        ]
    else:
        sender = "googleplay-noreply@google.com"
        subject = f"Google Play Order Receipt (GPA.{inv})"
        body = (
            f"Thanks for your Google Play renewal on {event_date.isoformat()}.\n"
            f"- Google One 100 GB (Monthly): Rs. 130.00 INR\n"
            f"- YouTube Music Premium (Individual, Monthly): Rs. 119.00 INR\n"
            f"Combined Total: Rs. 249.00 INR\n"
            f"Next billing date: {next_renewal.isoformat()}\n"
            f"Payment method: HDFC-5504"
        )
        items = [
            GroundTruthItem(
                merchant="Google One",
                plan_name="100 GB",
                account_hint="HDFC-5504",
                amount=Decimal("130.00"),
                currency="INR",
                frequency=Frequency.MONTHLY,
                event_date=event_date,
                next_renewal_date=next_renewal,
            ),
            GroundTruthItem(
                merchant="YouTube Music Premium",
                plan_name="Individual",
                account_hint="HDFC-5504",
                amount=Decimal("119.00"),
                currency="INR",
                frequency=Frequency.MONTHLY,
                event_date=event_date,
                next_renewal_date=next_renewal,
            ),
        ]
    return sender, subject, body, items, ["multi_item"]


def _make_renewal_reminder(
    split: str,
    m: MerchantProfile,
    event_date: date,
) -> tuple[str, str, str, list[GroundTruthItem], list[str]]:
    sym = _currency_symbol(m.currency)
    renew_on = event_date + timedelta(days=5)
    if split == "train":
        subject = f"Reminder: {m.merchant} renews on {renew_on.isoformat()}"
        body = (
            f"Heads up! Your {m.merchant} ({m.plan_name}) {m.frequency.value} subscription "
            f"will automatically renew on {renew_on.isoformat()}.\n"
            f"Upcoming charge: {sym}{m.amount} ({m.currency}).\n"
            f"Account hint: {m.account_hint or 'N/A'}."
        )
    else:
        subject = f"Upcoming auto-renewal for {m.merchant}"
        body = (
            f"In 5 days ({renew_on.isoformat()}), we will charge {sym}{m.amount} {m.currency} "
            f"for your {m.frequency.value} {m.merchant} - {m.plan_name} plan.\n"
            f"Notice sent: {event_date.isoformat()} | Account: {m.account_hint or 'on file'}."
        )
    item = GroundTruthItem(
        merchant=m.merchant,
        plan_name=m.plan_name,
        account_hint=m.account_hint,
        amount=m.amount,
        currency=m.currency,
        frequency=m.frequency,
        event_date=event_date,
        next_renewal_date=renew_on,
    )
    return m.sender, subject, body, [item], []


def _make_trial_ending(
    split: str,
    m: MerchantProfile,
    event_date: date,
    rng: random.Random,
) -> tuple[str, str, str, list[GroundTruthItem], list[str]]:
    omit_amount = rng.random() < 0.5
    end_date = event_date + timedelta(days=3)
    sym = _currency_symbol(m.currency)
    tags = ["no_amount"] if omit_amount else []

    if omit_amount:
        price_line = "After the trial, standard recurring charges apply unless you cancel."
        amount, currency = None, None
    else:
        price_line = (
            f"Unless cancelled, you will be billed {sym}{m.amount} ({m.currency}) "
            f"{m.frequency.value} starting {end_date.isoformat()}."
        )
        amount, currency = m.amount, m.currency

    if split == "train":
        subject = f"Your {m.merchant} free trial ends soon"
        body = (
            f"Your free trial for {m.merchant} ({m.plan_name}) ends on {end_date.isoformat()}.\n"
            f"{price_line}\nSent on {event_date.isoformat()}."
        )
    else:
        subject = f"Action needed: {m.merchant} trial expiring in 3 days"
        body = (
            f"This is a courtesy alert that your {m.plan_name} trial with {m.merchant} "
            f"concludes {end_date.isoformat()}.\n{price_line}\nDate: {event_date.isoformat()}."
        )
    item = GroundTruthItem(
        merchant=m.merchant,
        plan_name=m.plan_name,
        account_hint=None,
        amount=amount,
        currency=currency,
        frequency=m.frequency,
        event_date=event_date,
        next_renewal_date=end_date,
    )
    return m.sender, subject, body, [item], tags


def _make_payment_failed(
    split: str,
    m: MerchantProfile,
    event_date: date,
) -> tuple[str, str, str, list[GroundTruthItem], list[str]]:
    sym = _currency_symbol(m.currency)
    if split == "train":
        subject = f"Payment failed for {m.merchant}"
        body = (
            f"We could not process your {m.frequency.value} payment of {sym}{m.amount} "
            f"({m.currency}) for {m.merchant} ({m.plan_name}) on {event_date.isoformat()}.\n"
            f"Please update your payment method ({m.account_hint or 'saved card'}) to avoid "
            "interruption."
        )
    else:
        subject = f"Action required: Unable to renew {m.merchant} {m.plan_name}"
        body = (
            f"On {event_date.isoformat()}, your renewal attempt of {sym}{m.amount} {m.currency} "
            f"for {m.merchant} ({m.frequency.value}) was declined by your bank.\n"
            f"Account: {m.account_hint or 'default'}. We will retry in 48 hours."
        )
    item = GroundTruthItem(
        merchant=m.merchant,
        plan_name=m.plan_name,
        account_hint=m.account_hint,
        amount=m.amount,
        currency=m.currency,
        frequency=m.frequency,
        event_date=event_date,
        next_renewal_date=None,
    )
    return m.sender, subject, body, [item], []


def _make_refund(
    split: str,
    m: MerchantProfile,
    event_date: date,
) -> tuple[str, str, str, list[GroundTruthItem], list[str]]:
    sym = _currency_symbol(m.currency)
    if split == "train":
        subject = f"Refund processed by {m.merchant}"
        body = (
            f"We have issued a refund of {sym}{m.amount} ({m.currency}) for your "
            f"{m.merchant} ({m.plan_name}) {m.frequency.value} charge "
            f"on {event_date.isoformat()}.\n"
            f"It will reflect in account {m.account_hint or 'original method'} within 5-7 days."
        )
    else:
        subject = f"Your {m.merchant} refund of {sym}{m.amount} is on the way"
        body = (
            f"Refund confirmation ({event_date.isoformat()}): {sym}{m.amount} {m.currency} "
            f"credited back for {m.merchant} - {m.plan_name}.\n"
            f"Billing account: {m.account_hint or 'original payment source'}."
        )
    item = GroundTruthItem(
        merchant=m.merchant,
        plan_name=m.plan_name,
        account_hint=m.account_hint,
        amount=m.amount,
        currency=m.currency,
        frequency=m.frequency,
        event_date=event_date,
        next_renewal_date=None,
    )
    return m.sender, subject, body, [item], ["refund"]


def _make_cancellation(
    split: str,
    m: MerchantProfile,
    event_date: date,
    rng: random.Random,
) -> tuple[str, str, str, list[GroundTruthItem], list[str]]:
    omit_amount = rng.random() < 0.6
    tags = ["no_amount"] if omit_amount else []
    amount = None if omit_amount else m.amount
    currency = None if omit_amount else m.currency
    sym = _currency_symbol(m.currency)
    amt_text = "" if omit_amount else f" (last plan rate: {sym}{m.amount} {m.currency})"
    if split == "train":
        subject = f"Your {m.merchant} subscription has been cancelled"
        body = (
            f"We confirm that your {m.merchant} ({m.plan_name}) {m.frequency.value} plan"
            f"{amt_text} was cancelled on {event_date.isoformat()}.\n"
            "You will not be billed again."
        )
    else:
        subject = f"Cancellation confirmed: {m.merchant} {m.plan_name}"
        body = (
            f"As requested, auto-renewal for {m.merchant} - {m.plan_name}{amt_text} "
            f"has been turned off effective {event_date.isoformat()}."
        )
    item = GroundTruthItem(
        merchant=m.merchant,
        plan_name=m.plan_name,
        account_hint=None,
        amount=amount,
        currency=currency,
        frequency=m.frequency,
        event_date=event_date,
        next_renewal_date=None,
    )
    return m.sender, subject, body, [item], tags


def _make_price_change(
    split: str,
    m: MerchantProfile,
    event_date: date,
) -> tuple[str, str, str, list[GroundTruthItem], list[str]]:
    sym = _currency_symbol(m.currency)
    effective = event_date + timedelta(days=30)
    if split == "train":
        subject = f"Price update for your {m.merchant} plan"
        body = (
            f"Starting {effective.isoformat()}, the {m.frequency.value} price of your "
            f"{m.merchant} ({m.plan_name}) subscription will change from "
            f"{sym}{m.old_amount} to {sym}{m.amount} ({m.currency}).\n"
            f"Notice date: {event_date.isoformat()} | Account: {m.account_hint or 'N/A'}."
        )
    else:
        subject = f"Important: {m.merchant} {m.plan_name} rate change"
        body = (
            f"We're updating our pricing. Your {m.merchant} ({m.plan_name}) {m.frequency.value} "
            f"fee moves from {sym}{m.old_amount} {m.currency} to {sym}{m.amount} {m.currency} "
            f"on your billing cycle beginning {effective.isoformat()}.\n"
            f"Sent {event_date.isoformat()} | Account: {m.account_hint or 'on file'}."
        )
    item = GroundTruthItem(
        merchant=m.merchant,
        plan_name=m.plan_name,
        account_hint=m.account_hint,
        amount=m.amount,
        currency=m.currency,
        frequency=m.frequency,
        event_date=event_date,
        next_renewal_date=effective,
    )
    return m.sender, subject, body, [item], ["price_change"]


def _make_promo(
    split: str,
    rng: random.Random,
    event_date: date,
) -> tuple[str, str, str, list[GroundTruthItem], list[str]]:
    if split == "train":
        options = [
            (
                "offers@hotstar.com",
                "Save 40% when you upgrade to Annual!",
                "Festive deal! Upgrade to Disney+ Hotstar Annual for just Rs. 899/year. "
                "Subscribe today before the offer expires on Sunday. No charge has been made.",
            ),
            (
                "deals@spotify.com",
                "3 months of Premium for Rs. 59 only",
                "Come back to ad-free music. Try Spotify Premium now for Rs. 59/month for "
                "the first 3 months, then Rs. 119/month. Cancel anytime. Promotional offer.",
            ),
            (
                "marketing@swiggy.in",
                "Flat 60% OFF + Free Delivery with Swiggy One",
                "Limited-time promo! Unlock Swiggy One membership starting at Rs. 49. "
                "Don't miss out on weekend coupons.",
            ),
            (
                "hello@adobe.com",
                "Black Friday: 50% off Creative Cloud All Apps",
                "Special discount for new subscribers: $29.99/mo for the first year. "
                "Offer valid for eligible accounts only.",
            ),
        ]
    else:
        options = [
            (
                "promo@zomato.com",
                "Weekend Flash Sale: Gold at Rs. 30 for 3 months",
                "Enjoy extra 30% off dining out. Join Zomato Gold today — terms apply. "
                "This is a promotional message, not a billing receipt.",
            ),
            (
                "news@openai.com",
                "New features in Team plan — try it with your colleagues",
                "Bring your team together for $25/user/month billed annually. "
                "Upgrade whenever you're ready.",
            ),
            (
                "offers@airtel.in",
                "Upgrade your broadband speed & get OTT bundle free",
                "Switch to Rs. 999/month fiber plan and enjoy complimentary streaming apps. "
                "Click below to explore offers.",
            ),
            (
                "sales@linear.app",
                "Discover Enterprise workflows for growing teams",
                "See how teams save 5 hours per week. Book a demo or upgrade starting at "
                "$14/member/month.",
            ),
        ]
    sender, subject, body = rng.choice(options)
    body = f"{body}\nSent: {event_date.isoformat()}\nUnsubscribe from promotions anytime."
    return sender, subject, body, [], ["hard_negative", "promo"]


def _make_other(
    split: str,
    rng: random.Random,
    event_date: date,
) -> tuple[str, str, str, list[GroundTruthItem], list[str]]:
    otp = rng.randint(100000, 999999)
    acct = rng.randint(1000, 9999)
    if split == "train":
        options = [
            (
                "alerts@hdfcbank.net",
                "ATM Cash Withdrawal Alert",
                f"Rs. 5,000.00 was withdrawn from ATM using card ending {acct} on "
                f"{event_date.isoformat()}. Available balance: Rs. 42,310.50.",
                ["hard_negative", "bank_alert"],
            ),
            (
                "alerts@hdfcbank.net",
                "Salary Credited to Your Account",
                f"INR 85,000.00 has been credited to your account XX{acct} towards "
                f"SALARY on {event_date.isoformat()}.",
                ["hard_negative", "bank_alert"],
            ),
            (
                "auto-confirm@amazon.in",
                "Your Amazon.in order #402-1192837 has shipped",
                f"One-time order shipped on {event_date.isoformat()}: Mechanical Keyboard "
                f"(Qty: 1) - Total Rs. 3,499.00. Expected delivery in 2 days.",
                ["hard_negative", "one_time_order"],
            ),
            (
                "alerts@phonepe.com",
                "Money sent to Rahul Sharma via UPI",
                f"You paid Rs. 650.00 to Rahul Sharma (rahul@ybl) on {event_date.isoformat()} "
                f"for dinner split. UPI Ref: 6123{otp}.",
                ["hard_negative", "p2p_transfer"],
            ),
            (
                "noreply@hdfcbank.net",
                "Your One Time Password (OTP)",
                f"Use OTP {otp} to authorize your online login on {event_date.isoformat()}. "
                "Do not share this code with anyone.",
                ["hard_negative", "otp"],
            ),
            (
                "digest@technewsletter.dev",
                "Weekly Python Digest #214 — Subscribe to our podcast",
                f"Issue dated {event_date.isoformat()}. Thanks for being subscribed! "
                "Top reads on LangGraph, Pydantic v2, and SQLite. Click unsubscribe below.",
                ["hard_negative", "newsletter"],
            ),
        ]
    else:
        options = [
            (
                "estatement@icicibank.com",
                "Account Debit Alert: ATM Withdrawal",
                f"Cash withdrawal of Rs. 2,000.00 from A/c XX{acct} on {event_date.isoformat()} "
                "at MG Road ATM.",
                ["hard_negative", "bank_alert"],
            ),
            (
                "orders@flipkart.com",
                "Order Delivered: Running Shoes (Order OD339201)",
                f"Your one-time Flipkart order delivered on {event_date.isoformat()}. "
                "Amount paid: Rs. 2,199.00 via UPI.",
                ["hard_negative", "one_time_order"],
            ),
            (
                "alerts@icicibank.com",
                "NEFT Credit Received",
                f"INR 12,500.00 credited to XX{acct} on {event_date.isoformat()} "
                "from reimbursement batch.",
                ["hard_negative", "bank_alert"],
            ),
            (
                "noreply@paytm.com",
                "Sent Rs. 1,200 to Priya Verma",
                f"Paid Priya Verma (priya@paytm) Rs. 1,200.00 on {event_date.isoformat()} "
                f"for rent electricity share. Ref: PTM{otp}.",
                ["hard_negative", "p2p_transfer"],
            ),
            (
                "security@mybank.in",
                "Verification OTP for netbanking",
                f"Your 6-digit OTP is {otp}. Valid for 10 minutes ({event_date.isoformat()}).",
                ["hard_negative", "otp"],
            ),
            (
                "editor@aiweekly.co",
                "AI Weekly #88: Manage your email subscription",
                f"Edition {event_date.isoformat()}: New benchmarks and open-weights releases. "
                "Want to pause emails? Hit unsubscribe at the bottom of this newsletter.",
                ["hard_negative", "newsletter"],
            ),
        ]
    sender, subject, body, tags = rng.choice(options)
    return sender, subject, body, [], tags


def _generate_split(split: str, count: int) -> tuple[list[RawEmail], list[GroundTruthRecord]]:
    cfg = SPLIT_CONFIG[split]
    rng = random.Random(cfg["seed"])
    merchants: list[MerchantProfile] = cfg["merchants"]
    start_date: date = cfg["start_date"]
    span_days = (cfg["end_date"] - start_date).days

    email_types = _build_counts(count)
    rng.shuffle(email_types)

    emails: list[RawEmail] = []
    labels: list[GroundTruthRecord] = []
    duplicate_candidates: list[tuple[RawEmail, GroundTruthRecord]] = []

    for idx, email_type in enumerate(email_types, start=1):
        email_id = f"{split}_{idx:04d}"
        event_date = start_date + timedelta(days=rng.randint(0, span_days))
        received_at = datetime.combine(
            event_date,
            time(hour=rng.randint(6, 22), minute=rng.randint(0, 59)),
            tzinfo=UTC,
        )
        merchant = rng.choice(merchants)

        if email_type == EmailType.RECEIPT:
            if rng.random() < 0.12:
                sender, subject, body, items, tags = _make_multi_item_receipt(
                    split, event_date, rng
                )
            else:
                sender, subject, body, items, tags = _make_receipt(split, merchant, event_date, rng)
        elif email_type == EmailType.RENEWAL_REMINDER:
            sender, subject, body, items, tags = _make_renewal_reminder(split, merchant, event_date)
        elif email_type == EmailType.TRIAL_ENDING:
            sender, subject, body, items, tags = _make_trial_ending(
                split, merchant, event_date, rng
            )
        elif email_type == EmailType.PAYMENT_FAILED:
            sender, subject, body, items, tags = _make_payment_failed(split, merchant, event_date)
        elif email_type == EmailType.REFUND:
            sender, subject, body, items, tags = _make_refund(split, merchant, event_date)
        elif email_type == EmailType.CANCELLATION:
            sender, subject, body, items, tags = _make_cancellation(
                split, merchant, event_date, rng
            )
        elif email_type == EmailType.PRICE_CHANGE:
            sender, subject, body, items, tags = _make_price_change(split, merchant, event_date)
        elif email_type == EmailType.PROMO:
            sender, subject, body, items, tags = _make_promo(split, rng, event_date)
        else:
            sender, subject, body, items, tags = _make_other(split, rng, event_date)

        # Add formatting variety: forwarded threads and HTML clutter.
        is_html = False
        if rng.random() < 0.18:
            subject, body = _wrap_forwarded(sender, subject, body, event_date)
            tags.append("forwarded")
        elif rng.random() < 0.30:
            body = _wrap_html(subject, body, sender, rng)
            is_html = True
            tags.append("html_clutter")

        email = RawEmail(
            email_id=email_id,
            sender=sender,
            subject=subject,
            body=body,
            received_at=received_at,
            is_html=is_html,
            metadata={"split": split, "seed": cfg["seed"]},
        )
        label = GroundTruthRecord(
            email_id=email_id,
            email_type=email_type,
            expected_items=items,
            tags=sorted(set(tags)),
        )
        emails.append(email)
        labels.append(label)

        if (
            email_type == EmailType.RECEIPT
            and "multi_item" not in tags
            and len(duplicate_candidates) < 2
        ):
            duplicate_candidates.append((email, label))

    # Replace the last 2 single-item plain emails? Instead, append deterministic
    # duplicates only by replacing last 2 non-receipt items? Better: keep exact count
    # by duplicating the first 2 receipts and popping no needed items—swap the last
    # two `other` records? Simplest & exact: emit exact count requested.
    if duplicate_candidates:
        src_email, src_label = duplicate_candidates[0]
        # Overwrite the last item in the split if it is a duplicate-safe receipt?
        # Even cleaner: copy into an extra tagged duplicate ID only when requested count allows,
        # so total stays accurate with zero label drift.
        dup_id = f"{split}_{len(emails) + 1:04d}"
        dup_email = src_email.model_copy(
            update={
                "email_id": dup_id,
                "received_at": src_email.received_at + timedelta(minutes=15),
                "metadata": {**src_email.metadata, "duplicate_of": src_email.email_id},
            }
        )
        dup_label = src_label.model_copy(
            update={
                "email_id": dup_id,
                "tags": sorted(set(src_label.tags + ["duplicate"])),
            }
        )
        emails.append(dup_email)
        labels.append(dup_label)

    return emails, labels


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _write_split(
    split: str,
    emails: list[RawEmail],
    labels: list[GroundTruthRecord],
    *,
    force: bool,
) -> dict[str, Any]:
    cfg = SPLIT_CONFIG[split]
    split_dir = DATA_DIR / split
    manifest_path = split_dir / "manifest.json"
    if manifest_path.is_file() and not force:
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        if existing.get("frozen"):
            raise RuntimeError(
                f"Split '{split}' is frozen ({manifest_path}). Pass --force to overwrite."
            )

    split_dir.mkdir(parents=True, exist_ok=True)
    emails_path = split_dir / "emails.jsonl"
    labels_path = split_dir / "labels.jsonl"

    with emails_path.open("w", encoding="utf-8", newline="\n") as handle:
        for email in emails:
            handle.write(email.model_dump_json() + "\n")

    with labels_path.open("w", encoding="utf-8", newline="\n") as handle:
        for label in labels:
            handle.write(label.model_dump_json() + "\n")

    type_counts = Counter(label.email_type.value for label in labels)
    tag_counts = Counter(tag for label in labels for tag in label.tags)
    manifest = {
        "split": split,
        "seed": cfg["seed"],
        "frozen": cfg["frozen"],
        "total_emails": len(emails),
        "counts_by_email_type": dict(sorted(type_counts.items())),
        "counts_by_tag": dict(sorted(tag_counts.items())),
        "emails_sha256": _sha256_file(emails_path),
        "labels_sha256": _sha256_file(labels_path),
        "generator": "scripts/generate_synthetic_data.py",
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--split",
        choices=["train", "test", "all"],
        default="all",
        help="Which split to generate (default: all).",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=None,
        help="Base email count per split (before +1 duplicate receipt).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing frozen split.",
    )
    parser.add_argument(
        "--use-gemini",
        action="store_true",
        help="Paraphrase generated email bodies with Gemini (requires GEMINI_API_KEY).",
    )
    args = parser.parse_args()

    if args.use_gemini and not os.getenv("GEMINI_API_KEY"):
        raise SystemExit(
            "GEMINI_API_KEY is not set. Add it in Phase 5 (or .env) before using --use-gemini."
        )
    if args.use_gemini:
        raise SystemExit(
            "Gemini paraphrasing hook is reserved for once google-genai is installed in Phase 5."
        )

    splits = ["train", "test"] if args.split == "all" else [args.split]
    for split in splits:
        count = args.count if args.count is not None else SPLIT_CONFIG[split]["default_count"]
        emails, labels = _generate_split(split, count)
        manifest = _write_split(split, emails, labels, force=args.force)
        print(f"Generated {split}: {manifest['total_emails']} emails (frozen={manifest['frozen']})")
        for email_type, total in manifest["counts_by_email_type"].items():
            print(f"  {email_type:18s}: {total}")


if __name__ == "__main__":
    main()
