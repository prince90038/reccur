"""Smoke tests verifying the package installs and imports cleanly."""

import reccur
from reccur.api import create_app
from reccur.db.session import normalize_database_url


def test_package_imports() -> None:
    assert reccur.__doc__
    assert callable(create_app)


def test_normalize_database_url_for_managed_postgres() -> None:
    assert (
        normalize_database_url("postgres://user:pass@host/db?sslmode=require")
        == "postgresql+psycopg://user:pass@host/db?sslmode=require"
    )
    assert (
        normalize_database_url("postgresql://user:pass@host/db")
        == "postgresql+psycopg://user:pass@host/db"
    )
    assert (
        normalize_database_url("postgresql+psycopg://user:pass@host/db")
        == "postgresql+psycopg://user:pass@host/db"
    )
