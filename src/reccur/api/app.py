"""FastAPI application exposing Reccur's pipeline and subscription data over HTTP."""

from datetime import date
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Query
from sqlalchemy.orm import Session

from reccur import services
from reccur.api.deps import (
    EmailSourceFactory,
    build_scan_graph,
    get_cache,
    get_db,
    get_email_source_factory,
)
from reccur.api.schemas import (
    CurrencySpendResponse,
    HealthResponse,
    ScanRequest,
    ScanResponse,
    SpendSummaryResponse,
    SubscriptionResponse,
)
from reccur.extractor import ExtractionCache

DBSession = Annotated[Session, Depends(get_db)]
CacheDep = Annotated[ExtractionCache, Depends(get_cache)]
SourceFactoryDep = Annotated[EmailSourceFactory, Depends(get_email_source_factory)]


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(
        title="Reccur API",
        version="0.1.0",
        description="Subscription and payment tracker powered by LangGraph, Gemini, and Postgres.",
    )

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.post("/scan", response_model=ScanResponse, tags=["pipeline"])
    def scan(
        payload: ScanRequest,
        db: DBSession,
        cache: CacheDep,
        source_factory: SourceFactoryDep,
    ) -> ScanResponse:
        source = source_factory(payload.split)
        graph = build_scan_graph(cache=cache, allow_live_calls=payload.allow_live_calls)
        summary = services.scan_emails(
            db,
            source=source,
            graph=graph,
            limit=payload.limit,
            cache=cache,
            allow_live_calls=payload.allow_live_calls,
        )
        return ScanResponse.model_validate(summary)

    @app.get("/subscriptions", response_model=list[SubscriptionResponse], tags=["subscriptions"])
    def list_subscriptions(
        db: DBSession,
        status: Annotated[Literal["active", "cancelled", "stale"] | None, Query()] = None,
    ) -> list[SubscriptionResponse]:
        rows = services.list_subscriptions(db, status=status)
        return [SubscriptionResponse.model_validate(row) for row in rows]

    @app.get(
        "/payments/upcoming",
        response_model=list[SubscriptionResponse],
        tags=["payments"],
    )
    def list_upcoming_payments(
        db: DBSession,
        days: Annotated[int, Query(ge=1, le=365)] = 30,
        as_of: Annotated[date | None, Query()] = None,
    ) -> list[SubscriptionResponse]:
        rows = services.list_upcoming_payments(db, days=days, as_of=as_of)
        return [SubscriptionResponse.model_validate(row) for row in rows]

    @app.get("/spend/summary", response_model=SpendSummaryResponse, tags=["spend"])
    def spend_summary(db: DBSession) -> SpendSummaryResponse:
        totals = services.get_spend_summary(db)
        return SpendSummaryResponse(
            currencies=[CurrencySpendResponse.model_validate(item) for item in totals]
        )

    return app


app = create_app()
