"""FastAPI application exposing Reccur's pipeline and subscription data over HTTP."""

import json
from collections.abc import Iterator
from datetime import date
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from reccur import services
from reccur.api.deps import (
    EmailSourceFactory,
    build_scan_graph,
    get_cache,
    get_chat_model,
    get_db,
    get_email_source_factory,
)
from reccur.api.schemas import (
    ChatRequest,
    ChatResponse,
    ChatToolCallResponse,
    CurrencySpendResponse,
    HealthResponse,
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

DBSession = Annotated[Session, Depends(get_db)]
CacheDep = Annotated[ExtractionCache, Depends(get_cache)]
SourceFactoryDep = Annotated[EmailSourceFactory, Depends(get_email_source_factory)]
ChatModelDep = Annotated[ChatModelClient, Depends(get_chat_model)]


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
    def chat(payload: ChatRequest, db: DBSession, model: ChatModelDep) -> ChatResponse:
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
    def chat_stream(payload: ChatRequest, db: DBSession, model: ChatModelDep) -> StreamingResponse:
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
