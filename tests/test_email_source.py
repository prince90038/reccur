"""Unit tests for EmailSource, FileEmailSource, and synthetic train/test splits."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from reccur.email_source import EmailSource, FileEmailSource, GroundTruthRecord, RawEmail
from reccur.schemas import EmailType

REPO_ROOT = Path(__file__).resolve().parent.parent
TRAIN_DIR = REPO_ROOT / "data" / "train"
TEST_DIR = REPO_ROOT / "data" / "test"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_file_email_source_satisfies_protocol() -> None:
    source = FileEmailSource(TRAIN_DIR)
    assert isinstance(source, EmailSource)


def test_file_email_source_reads_both_splits_with_matching_labels() -> None:
    for split_dir in (TRAIN_DIR, TEST_DIR):
        source = FileEmailSource(split_dir)
        emails = source.fetch_emails()
        labels = source.load_labels()
        manifest = json.loads((split_dir / "manifest.json").read_text(encoding="utf-8"))

        assert len(emails) == manifest["total_emails"]
        assert len(labels) == manifest["total_emails"]
        assert [e.email_id for e in emails] == [lbl.email_id for lbl in labels]

        present_types = {lbl.email_type for lbl in labels}
        assert present_types == set(EmailType)


def test_file_email_source_respects_limit(tmp_path: Path) -> None:
    emails_path = tmp_path / "emails.jsonl"
    rows = [
        RawEmail(
            email_id=f"e_{i}",
            sender="billing@example.com",
            subject=f"Receipt {i}",
            body="Paid Rs. 100.00 INR",
            received_at=datetime(2026, 1, 1, tzinfo=UTC),
        ).model_dump_json()
        for i in range(5)
    ]
    emails_path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    source = FileEmailSource(tmp_path)
    assert len(source.fetch_emails(limit=2)) == 2
    assert len(source.fetch_emails(limit=0)) == 0
    with pytest.raises(ValueError, match="non-negative"):
        source.fetch_emails(limit=-1)


def test_file_email_source_errors_on_missing_dir_or_bad_json(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        FileEmailSource(tmp_path / "missing")

    (tmp_path / "emails.jsonl").write_text("{not-json}\n", encoding="utf-8")
    source = FileEmailSource(tmp_path)
    with pytest.raises(ValueError, match="line 1"):
        source.fetch_emails()


def test_ground_truth_validation_rules() -> None:
    with pytest.raises(ValueError, match="must not contain expected_items"):
        GroundTruthRecord(
            email_id="x1",
            email_type=EmailType.PROMO,
            expected_items=[{"merchant": "Netflix", "amount": "499.00", "currency": "INR"}],
        )

    valid_cancel = GroundTruthRecord(
        email_id="x2",
        email_type=EmailType.CANCELLATION,
        expected_items=[{"merchant": "Netflix"}],
    )
    assert valid_cancel.expected_items[0].amount is None


def test_train_and_test_splits_are_disjoint() -> None:
    train_emails = FileEmailSource(TRAIN_DIR).fetch_emails()
    test_emails = FileEmailSource(TEST_DIR).fetch_emails()

    train_ids = {e.email_id for e in train_emails}
    test_ids = {e.email_id for e in test_emails}
    assert train_ids.isdisjoint(test_ids)

    train_bodies = {e.body for e in train_emails}
    test_bodies = {e.body for e in test_emails}
    assert train_bodies.isdisjoint(test_bodies)


def test_frozen_test_split_matches_manifest_checksums() -> None:
    manifest = json.loads((TEST_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["frozen"] is True
    assert _sha256(TEST_DIR / "emails.jsonl") == manifest["emails_sha256"]
    assert _sha256(TEST_DIR / "labels.jsonl") == manifest["labels_sha256"]


def test_ground_truth_fields_appear_in_email_text() -> None:
    for split_dir in (TRAIN_DIR, TEST_DIR):
        source = FileEmailSource(split_dir)
        emails = {e.email_id: e for e in source.fetch_emails()}
        for label in source.load_labels():
            email = emails[label.email_id]
            haystack = f"{email.subject}\n{email.body}".lower()
            for item in label.expected_items:
                for token in item.merchant.lower().split():
                    assert token in haystack, f"{label.email_id}: missing merchant token '{token}'"
                if item.plan_name is not None:
                    assert item.plan_name.lower() in haystack, (
                        f"{label.email_id}: missing plan '{item.plan_name}'"
                    )
                if item.account_hint is not None:
                    assert item.account_hint.lower() in haystack, (
                        f"{label.email_id}: missing account_hint '{item.account_hint}'"
                    )
                if item.amount is not None:
                    assert str(item.amount) in haystack, (
                        f"{label.email_id}: missing amount '{item.amount}'"
                    )
