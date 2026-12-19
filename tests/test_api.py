"""API integration tests using FastAPI TestClient against transactional Postgres."""

from __future__ import annotations

import json
from collections.abc import Generator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from alembic import command
from reccur.api import create_app
from reccur.api.deps import get_cache, get_db, get_email_source_factory
from reccur.cleaning import normalize_email
from reccur.db import create_db_engine
from reccur.db.session import get_database_url
from reccur.email_source import RawEmail
from reccur.extractor import PROMPT_VERSION, ExtractionCache, get_configured_model
from reccur.persistence import persist_extraction
from reccur.schemas import EmailType, ExtractedItem, ExtractionResult, Frequency

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def db_engine():
    alembic_cfg = Config(str(REPO_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", get_database_url())
    command.upgrade(alembic_cfg, "head")
    engine = create_db_engine(get_database_url())
    yield engine
    engine.dispose()


@pytest.fixture()
def db_session(db_engine) -> Generator[Session, None, None]:
    connection = db_engine.connect()
    transaction = connection.begin()
    connection.execute(
        text(
            "TRUNCATE payments, subscription_events, subscriptions, "
            "processed_emails, review_queue RESTART IDENTITY CASCADE"
        )
    )
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture()
def client(db_session: Session, tmp_path: Path) -> Generator[TestClient, None, None]:
    app = create_app()
    cache = ExtractionCache(tmp_path / "api_cache.json")

    def _override_db() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_cache] = lambda: cache
    with TestClient(app) as test_client:
        yield test_client


def _seed_subscriptions(session: Session) -> None:
    inr_charge = ExtractionResult(
        email_type=EmailType.RECEIPT,
        items=[
            ExtractedItem(
                merchant="Disney+ Hotstar",
                plan_name="Super",
                account_hint="HDFC-4821",
                amount=Decimal("299.00"),
                currency="INR",
                frequency=Frequency.QUARTERLY,
                event_date=date(2026, 4, 15),
                next_renewal_date=date(2026, 5, 10),
                confidence=0.96,
            )
        ],
    )
    inr_refund = ExtractionResult(
        email_type=EmailType.REFUND,
        items=[
            ExtractedItem(
                merchant="Disney+ Hotstar",
                plan_name="Super",
                account_hint="HDFC-4821",
                amount=Decimal("50.00"),
                currency="INR",
                frequency=Frequency.QUARTERLY,
                event_date=date(2026, 4, 20),
                confidence=0.95,
            )
        ],
    )
    usd_charge = ExtractionResult(
        email_type=EmailType.RECEIPT,
        items=[
            ExtractedItem(
                merchant="ChatGPT Plus",
                plan_name="Plus",
                account_hint="VISA-8812",
                amount=Decimal("20.00"),
                currency="USD",
                frequency=Frequency.MONTHLY,
                event_date=date(2026, 4, 2),
                next_renewal_date=date(2026, 6, 15),
                confidence=0.98,
            )
        ],
    )
    cancelled = ExtractionResult(
        email_type=EmailType.CANCELLATION,
        items=[
            ExtractedItem(
                merchant="Netflix",
                plan_name="Standard",
                amount=Decimal("499.00"),
                currency="INR",
                frequency=Frequency.MONTHLY,
                event_date=date(2026, 4, 1),
                confidence=0.97,
            )
        ],
    )
    persist_extraction(
        session,
        email_id="s1",
        content_hash="1" * 64,
        received_date=date(2026, 4, 15),
        extraction=inr_charge,
    )
    persist_extraction(
        session,
        email_id="s2",
        content_hash="2" * 64,
        received_date=date(2026, 4, 20),
        extraction=inr_refund,
    )
    persist_extraction(
        session,
        email_id="s3",
        content_hash="3" * 64,
        received_date=date(2026, 4, 2),
        extraction=usd_charge,
    )
    persist_extraction(
        session,
        email_id="s4",
        content_hash="4" * 64,
        received_date=date(2026, 4, 1),
        extraction=cancelled,
    )
    session.flush()


def test_health_and_openapi_list_all_endpoints(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}

    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    paths = set(openapi.json()["paths"].keys())
    assert {
        "/health",
        "/scan",
        "/subscriptions",
        "/payments/upcoming",
        "/spend/summary",
    }.issubset(paths)


def test_list_subscriptions_and_filter_by_status(client: TestClient, db_session: Session) -> None:
    _seed_subscriptions(db_session)

    all_subs = client.get("/subscriptions")
    assert all_subs.status_code == 200
    assert len(all_subs.json()) == 3

    active_subs = client.get("/subscriptions", params={"status": "active"})
    assert active_subs.status_code == 200
    assert {s["merchant"] for s in active_subs.json()} == {"disney+ hotstar", "chatgpt plus"}

    cancelled_subs = client.get("/subscriptions", params={"status": "cancelled"})
    assert cancelled_subs.status_code == 200
    assert [s["merchant"] for s in cancelled_subs.json()] == ["netflix"]


def test_upcoming_payments_respects_days_window(client: TestClient, db_session: Session) -> None:
    _seed_subscriptions(db_session)

    resp = client.get("/payments/upcoming", params={"days": 30, "as_of": "2026-05-01"})
    assert resp.status_code == 200
    merchants = [row["merchant"] for row in resp.json()]
    assert merchants == ["disney+ hotstar"]

    wider = client.get("/payments/upcoming", params={"days": 60, "as_of": "2026-05-01"})
    assert wider.status_code == 200
    assert [row["merchant"] for row in wider.json()] == ["disney+ hotstar", "chatgpt plus"]


def test_spend_summary_grouped_per_currency(client: TestClient, db_session: Session) -> None:
    _seed_subscriptions(db_session)

    resp = client.get("/spend/summary")
    assert resp.status_code == 200
    by_currency = {row["currency"]: row for row in resp.json()["currencies"]}
    assert set(by_currency.keys()) == {"INR", "USD"}

    # INR: 299 quarterly -> 1196/year, 99.67/month; net spend = 299 - 50 refund = 249.00.
    assert Decimal(by_currency["INR"]["yearly_recurring"]) == Decimal("1196.00")
    assert Decimal(by_currency["INR"]["monthly_recurring"]) == Decimal("99.67")
    assert Decimal(by_currency["INR"]["net_spend"]) == Decimal("249.00")

    # USD: 20 monthly -> 240/year, 20.00/month; net spend = 20.00.
    assert Decimal(by_currency["USD"]["yearly_recurring"]) == Decimal("240.00")
    assert Decimal(by_currency["USD"]["monthly_recurring"]) == Decimal("20.00")
    assert Decimal(by_currency["USD"]["net_spend"]) == Decimal("20.00")


def test_scan_endpoint_persists_cached_emails_and_is_idempotent(
    db_session: Session,
    tmp_path: Path,
) -> None:
    split_dir = tmp_path / "mini_split"
    split_dir.mkdir()
    email = RawEmail(
        email_id="api_scan_1",
        sender="billing@hotstar.com",
        subject="Your Disney+ Hotstar receipt",
        body="Amount charged: Rs. 299.00 (INR). Billing frequency: quarterly.",
        received_at=datetime(2026, 5, 1, tzinfo=UTC),
    )
    otp = RawEmail(
        email_id="api_scan_otp",
        sender="noreply@hdfcbank.net",
        subject="Your One Time Password (OTP)",
        body="Use OTP 123456.",
        received_at=datetime(2026, 5, 2, tzinfo=UTC),
    )
    (split_dir / "emails.jsonl").write_text(
        json.dumps(email.model_dump(mode="json"))
        + "\n"
        + json.dumps(otp.model_dump(mode="json"))
        + "\n",
        encoding="utf-8",
    )

    cache = ExtractionCache(tmp_path / "scan_cache.json")
    norm = normalize_email(email)
    cache.set(
        content_hash=norm.content_hash,
        prompt_version=PROMPT_VERSION,
        model=get_configured_model(),
        result=ExtractionResult(
            email_type=EmailType.RECEIPT,
            items=[
                ExtractedItem(
                    merchant="Disney+ Hotstar",
                    plan_name="Super",
                    account_hint="HDFC-4821",
                    amount=Decimal("299.00"),
                    currency="INR",
                    frequency=Frequency.QUARTERLY,
                    event_date=date(2026, 5, 1),
                    next_renewal_date=date(2026, 7, 30),
                    confidence=0.95,
                )
            ],
        ),
    )

    from reccur.email_source import FileEmailSource

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_cache] = lambda: cache
    app.dependency_overrides[get_email_source_factory] = lambda: (
        lambda _split: FileEmailSource(split_dir)
    )

    with TestClient(app) as tc:
        first = tc.post("/scan", json={"split": "train", "limit": 10, "allow_live_calls": False})
        assert first.status_code == 200
        assert first.json()["persisted"] == 1
        assert first.json()["filtered_out"] == 1
        assert first.json()["payments_inserted"] == 1

        second = tc.post("/scan", json={"split": "train", "limit": 10, "allow_live_calls": False})
        assert second.status_code == 200
        assert second.json()["duplicates"] == 2
        assert second.json()["payments_inserted"] == 0
