"""Database session and engine helpers."""

import os

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

DEFAULT_DATABASE_URL = "postgresql+psycopg://reccur:reccur@localhost:5432/reccur"


def normalize_database_url(url: str) -> str:
    """Ensure managed Postgres URLs use the psycopg v3 SQLAlchemy driver."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


def get_database_url() -> str:
    """Return normalized DATABASE_URL from env, falling back to local Docker Postgres."""
    return normalize_database_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))


def create_db_engine(database_url: str | None = None) -> Engine:
    """Create a SQLAlchemy engine with pool_pre_ping enabled."""
    resolved = normalize_database_url(database_url) if database_url else get_database_url()
    return create_engine(resolved, pool_pre_ping=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a session factory bound to the given engine."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
