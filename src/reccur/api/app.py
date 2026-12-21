"""FastAPI application exposing Reccur's pipeline and subscription data over HTTP."""

import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from reccur import services
from reccur.api.deps import (
    EmailSourceFactory,
    build_scan_graph,
    get_cache,
    get_chat_model,
    get_db,
    get_email_source_factory,
    get_insights_cache_path,
)
from reccur.api.schemas import (
    AiInsightsRequest,
    AiInsightsResponse,
    ChatRequest,
    ChatResponse,
    ChatToolCallResponse,
    CurrencySpendResponse,
    HealthResponse,
    InsightHighlightResponse,
    InsightsResponse,
    ResolveReviewResponse,
    ReviewActionRequest,
    ReviewEditRequest,
    ReviewQueueItemResponse,
    ScanRequest,
    ScanResponse,
    SpendSummaryResponse,
    SubscriptionResponse,
)
from reccur.chat_agent import ChatModelClient, run_chat, stream_chat
from reccur.extractor import ExtractionCache
from reccur.guardrails import (
    DailyCallBudget,
    SlidingWindowRateLimiter,
    get_chat_rate_limit_per_min,
    get_daily_live_llm_budget,
    get_max_emails_per_scan,
    get_scan_rate_limit_per_min,
)
from reccur.insights import (
    build_insights_snapshot,
    generate_ai_insights,
    get_cached_ai_insights,
)
from reccur.observability import configure_langsmith

DBSession = Annotated[Session, Depends(get_db)]
CacheDep = Annotated[ExtractionCache, Depends(get_cache)]
SourceFactoryDep = Annotated[EmailSourceFactory, Depends(get_email_source_factory)]
ChatModelDep = Annotated[ChatModelClient, Depends(get_chat_model)]
InsightsCachePathDep = Annotated[Path, Depends(get_insights_cache_path)]

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    tracing = configure_langsmith()
    chat_limiter = SlidingWindowRateLimiter(max_requests=get_chat_rate_limit_per_min())
    scan_limiter = SlidingWindowRateLimiter(max_requests=get_scan_rate_limit_per_min())
    daily_budget = DailyCallBudget(max_calls_per_day=get_daily_live_llm_budget())
    max_scan_emails = get_max_emails_per_scan()

    app = FastAPI(
        title="Reccur API",
        version="0.1.0",
        description="Subscription and payment tracker powered by LangGraph, Gemini, and Postgres.",
    )
    app.state.tracing = tracing
    app.state.chat_limiter = chat_limiter
    app.state.scan_limiter = scan_limiter
    app.state.daily_budget = daily_budget

    def _client_key(request: Request) -> str:
        return request.client.host if request.client is not None else "unknown"

    def _enforce_rate_limit(limiter: SlidingWindowRateLimiter, request: Request, name: str) -> None:
        result = limiter.check(_client_key(request))
        if not result.allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded for {name}. Try again shortly.",
                headers={"Retry-After": str(result.retry_after_seconds)},
            )

    def _consume_budget(count: int = 1) -> None:
        if not daily_budget.try_consume(count):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Daily live LLM call budget reached. Try again tomorrow.",
            )

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse(url="/ui/", status_code=status.HTTP_307_TEMPORARY_REDIRECT)

    if WEB_DIR.is_dir():
        app.mount("/ui", StaticFiles(directory=WEB_DIR, html=True), name="ui")

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.post("/scan", response_model=ScanResponse, tags=["pipeline"])
    def scan(
        payload: ScanRequest,
        request: Request,
        db: DBSession,
        cache: CacheDep,
        source_factory: SourceFactoryDep,
    ) -> ScanResponse:
        _enforce_rate_limit(scan_limiter, request, "/scan")
        if payload.limit > max_scan_emails:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"limit {payload.limit} exceeds MAX_EMAILS_PER_SCAN ({max_scan_emails}).",
            )
        if payload.allow_live_calls:
            _consume_budget(1)
        source = source_factory(payload.split)
        graph = build_scan_graph(cache=cache, allow_live_calls=payload.allow_live_calls)
        summary = services.scan_emails(
            db,
            source=source,
            graph=graph,
            limit=payload.limit,
            cache=cache,
            allow_live_calls=payload.allow_live_calls,
            reset_existing=payload.reset_existing,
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

    @app.get("/insights", response_model=InsightsResponse, tags=["insights"])
    def get_insights(
        db: DBSession,
        as_of: Annotated[date | None, Query()] = None,
    ) -> InsightsResponse:
        snapshot = build_insights_snapshot(db, as_of=as_of)
        return InsightsResponse(
            as_of=snapshot.as_of,
            snapshot_hash=snapshot.snapshot_hash,
            highlights=[InsightHighlightResponse.model_validate(h) for h in snapshot.highlights],
            facts=snapshot.facts,
        )

    @app.post("/insights/ai", response_model=AiInsightsResponse, tags=["insights"])
    def create_ai_insights(
        payload: AiInsightsRequest,
        request: Request,
        db: DBSession,
        model: ChatModelDep,
        cache_path: InsightsCachePathDep,
    ) -> AiInsightsResponse:
        _enforce_rate_limit(chat_limiter, request, "/insights/ai")
        snapshot = build_insights_snapshot(db, as_of=payload.as_of)
        if not payload.force_refresh:
            cached = get_cached_ai_insights(
                snapshot.snapshot_hash,
                cache_path=cache_path,
                facts=snapshot.facts,
            )
            if cached is not None:
                return AiInsightsResponse.model_validate(cached)
        _consume_budget(1)
        result = generate_ai_insights(
            snapshot,
            model=model,
            cache_path=cache_path,
            force_refresh=payload.force_refresh,
        )
        return AiInsightsResponse.model_validate(result)

    def _run_review_action(
        db: Session,
        *,
        review_id: int,
        action: Literal["approve", "edit", "drop"],
        resolved_by: str,
        email_type=None,
        items=None,
    ) -> ResolveReviewResponse:
        try:
            kwargs: dict[str, object] = {
                "review_id": review_id,
                "action": action,
                "resolved_by": resolved_by,
            }
            if email_type is not None:
                kwargs["email_type"] = email_type
            if items is not None:
                kwargs["items"] = items
            result = services.resolve_review_item(db, **kwargs)  # type: ignore[arg-type]
            return ResolveReviewResponse.model_validate(result)
        except services.ReviewNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except services.ReviewAlreadyResolvedError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except services.ReviewValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

    @app.get("/review", response_model=list[ReviewQueueItemResponse], tags=["review"])
    def list_review(
        db: DBSession,
        resolved: Annotated[bool | None, Query()] = None,
    ) -> list[ReviewQueueItemResponse]:
        rows = services.list_review_items(db, resolved=resolved)
        return [ReviewQueueItemResponse.model_validate(row) for row in rows]

    @app.post(
        "/review/{review_id}/approve",
        response_model=ResolveReviewResponse,
        tags=["review"],
    )
    def approve_review(
        review_id: int,
        db: DBSession,
        payload: ReviewActionRequest | None = None,
    ) -> ResolveReviewResponse:
        actor = payload.resolved_by if payload is not None else "human"
        return _run_review_action(db, review_id=review_id, action="approve", resolved_by=actor)

    @app.post(
        "/review/{review_id}/edit",
        response_model=ResolveReviewResponse,
        tags=["review"],
    )
    def edit_review(
        review_id: int,
        payload: ReviewEditRequest,
        db: DBSession,
    ) -> ResolveReviewResponse:
        return _run_review_action(
            db,
            review_id=review_id,
            action="edit",
            resolved_by=payload.resolved_by,
            email_type=payload.email_type,
            items=payload.items,
        )

    @app.post(
        "/review/{review_id}/drop",
        response_model=ResolveReviewResponse,
        tags=["review"],
    )
    def drop_review(
        review_id: int,
        db: DBSession,
        payload: ReviewActionRequest | None = None,
    ) -> ResolveReviewResponse:
        actor = payload.resolved_by if payload is not None else "human"
        return _run_review_action(db, review_id=review_id, action="drop", resolved_by=actor)

    @app.post("/chat", response_model=ChatResponse, tags=["chat"])
    def chat(
        payload: ChatRequest,
        request: Request,
        db: DBSession,
        model: ChatModelDep,
    ) -> ChatResponse:
        _enforce_rate_limit(chat_limiter, request, "/chat")
        _consume_budget(1)
        result = run_chat(
            session=db,
            question=payload.question,
            model=model,
            as_of=payload.as_of,
        )
        return ChatResponse(
            answer=result.answer,
            tool_calls=[
                ChatToolCallResponse(name=tc["name"], args=tc["args"], result=tc["result"])
                for tc in result.tool_calls
            ],
            ungrounded_numbers=result.ungrounded_numbers,
        )

    @app.post("/chat/stream", tags=["chat"])
    def chat_stream(
        payload: ChatRequest,
        request: Request,
        db: DBSession,
        model: ChatModelDep,
    ) -> StreamingResponse:
        _enforce_rate_limit(chat_limiter, request, "/chat/stream")
        _consume_budget(1)

        def event_generator() -> Iterator[str]:
            try:
                for event in stream_chat(
                    session=db,
                    question=payload.question,
                    model=model,
                    as_of=payload.as_of,
                ):
                    yield f"data: {json.dumps(event, default=str)}\n\n"
            except Exception as exc:
                err_event = {"type": "error", "detail": str(exc)}
                yield f"data: {json.dumps(err_event)}\n\n"

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


app = create_app()
