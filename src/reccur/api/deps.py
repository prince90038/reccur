"""FastAPI dependency providers for DB sessions, email sources, and the pipeline graph."""

from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from reccur.chat_agent import ChatModelClient, GeminiChatModel
from reccur.db.session import create_db_engine, create_session_factory
from reccur.email_source import EmailSource, FileEmailSource
from reccur.extractor import DEFAULT_CACHE_PATH, ExtractionCache
from reccur.insights import DEFAULT_INSIGHTS_CACHE_PATH
from reccur.pipeline import build_pipeline

EmailSourceFactory = Callable[[str], EmailSource]


def get_email_source_factory() -> EmailSourceFactory:
    """Return a factory creating EmailSource instances for a dataset split."""
    return build_email_source


_session_factory: sessionmaker[Session] | None = None


def _get_session_factory() -> sessionmaker[Session]:
    global _session_factory
    if _session_factory is None:
        _session_factory = create_session_factory(create_db_engine())
    return _session_factory


def get_db() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy Session per request and close it cleanly."""
    session = _get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def get_cache() -> ExtractionCache:
    """Return the local extraction disk cache."""
    return ExtractionCache(DEFAULT_CACHE_PATH)


def build_email_source(split: str) -> EmailSource:
    """Return the FileEmailSource for a synthetic dataset split."""
    return FileEmailSource(Path("data") / split)


def build_scan_graph(*, cache: ExtractionCache, allow_live_calls: bool) -> Any:
    """Return a compiled LangGraph pipeline configured for /scan."""
    return build_pipeline(cache=cache, allow_live_calls=allow_live_calls)


def get_chat_model() -> ChatModelClient:
    """Return the Gemini function-calling chat model client for /chat."""
    return GeminiChatModel()


def get_insights_cache_path() -> Path:
    """Return the local cache path used by POST /insights/ai."""
    return DEFAULT_INSIGHTS_CACHE_PATH
