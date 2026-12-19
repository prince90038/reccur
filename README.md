# Reccur

AI agent built with LangGraph, Gemini, FastAPI, PostgreSQL, and Streamlit that detects recurring subscriptions from billing emails, tracks renewals, and answers questions in natural language.

## Docs

- [Project Plan](docs/project-plan.md)
- [Implementation Plan & Progress](docs/implementation-plan.md)

## Quick start (Phase 0)

1. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Start PostgreSQL 16:
   ```powershell
   docker compose up -d
   ```
3. Verify Postgres connection:
   ```powershell
   docker compose exec postgres psql -U reccur -d reccur -c "SELECT version();"
   ```
4. Install dev dependencies and run checks:
   ```powershell
   uv sync --dev
   uv run ruff check .
   uv run ruff format --check .
   uv run pytest
   ```
5. Enable pre-commit hooks:
   ```powershell
   uv run pre-commit install
   ```
