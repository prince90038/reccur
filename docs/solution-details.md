# Reccur — Complete Solution Details & Interview Guide

A plain-language, end-to-end guide to **Reccur**: the problem it solves, how the system works, every file's job, Docker and AWS commands, and interview Q&A so you can explain any part of the project clearly.

> **Quick links:** [README](../README.md) · [Evaluation Report](eval-report.md) · [AWS Deployment Guide](deploy-aws.md) · [Implementation Plan](implementation-plan.md) · [Project Plan](project-plan.md)

---

## 1. The Problem

People forget recurring subscriptions (cloud storage, streaming, SaaS tools, autopay mandates), miss price increases, get caught by renewals, and get confused by duplicate emails (for example, receiving **both** a merchant receipt and a bank/UPI alert for the same payment).

Building a reliable tracker from emails is harder than it sounds:

1. **Regex breaks easily:** every company formats emails differently (HTML tables, forwarded threads, reminders, refunds, cancellations, price changes, promos).
2. **Naive LLM chatbots hallucinate math:** if you ask an LLM to read raw emails and add totals, it makes arithmetic mistakes and guesses missing numbers.
3. **One charge can produce two emails:** a Netflix receipt and a bank autopay alert for the same amount on the same day must count as **one** payment, not two.
4. **Raw emails contain sensitive data:** card numbers, account IDs, OTPs, and UPI VPAs should never be sent raw to an external LLM API.
5. **Ambiguous or multi-item emails happen:** a single app-store receipt can bundle two subscriptions, or an extraction can fail validation or have low confidence — those need a safe human review step instead of corrupting the database.
6. **Public demos can rack up API bills or abuse:** without rate limits, scan caps, caching, and daily LLM budgets, anyone opening a public URL could exhaust your Gemini quota.

---

## 2. The Solution (In Simple Language)

**One-line summary:** *Reccur is an agentic subscription and payment tracker that turns messy billing emails into clean, deduplicated PostgreSQL records, flags uncertain items for human review, shows interactive charts and insights, and lets you ask questions through a SQL-grounded streaming AI chat.*

### How it works in 5 simple steps

1. **Ingest & Clean (before calling AI):** read emails through a swappable `EmailSource` interface (`FileEmailSource` now; `GmailEmailSource` later). Strip HTML, cut quoted replies (keeping forwarded bodies), mask sensitive info (cards, accounts, OTPs, UPI VPAs), hash the content, and drop obvious junk/promos with cheap rules (`0` LLM calls for dropped emails).
2. **Extract & Validate with LangGraph + Gemini:** one structured Gemini call (`gemini-2.5-flash`) returns strict JSON matching a Pydantic v2 schema (`ExtractionResult`). A `validate` node checks types and real-world plausibility (positive amounts, valid currency, sensible dates). If invalid, it retries once with the error message. Valid results are cached on disk so repeated demos cost **0 API calls**.
3. **Dedupe, Merge, or Route to Review:**
   - Confident single-item results go into PostgreSQL with idempotent rules (matching subscriptions on `(merchant, currency, plan_name, account_hint)` — never on amount — and collapsing receipt + bank alert charges within `±2` days).
   - Multi-item receipts, low-confidence extractions, or outputs that still fail validation after retry go to `review_queue` for a human to approve, edit, or drop.
4. **Serve API, Insights & Dashboard (one server):** FastAPI serves the REST API, SSE streaming chat, and the zero-dependency HTML/CSS/JS dashboard at `/ui/`. Deterministic insights run pure SQL/Python checks; an optional AI brief summarizes those facts and caches the result by `snapshot_hash`.
5. **Answer Questions Safely (grounded chat):** a second LangGraph agent (`agent ↔ tools`) answers user questions **only** by calling 6 read-only SQL tools. Numbers are calculated by PostgreSQL/Python, never invented by the LLM. A scope guard refuses off-topic prompts that call 0 tools, and a post-check flags any ungrounded numbers.

---

## 3. Architecture

### Full System Architecture

```mermaid
flowchart TB
    subgraph Client["Web Client (Browser)"]
        UI["Zero-Dependency Web Dashboard (/ui/)<br/>HTML / CSS / JS · SVG Charts · Dark/Light<br/>Hamburger Drawer · Review Tab · Chat Popup"]
    end

    subgraph Runtime["Single FastAPI Container (uvicorn · port 8000)"]
        API["FastAPI Backend (api/app.py)<br/>REST + Static /ui/ + SSE /chat/stream"]
        Guard["Guardrails (guardrails.py)<br/>Rate limits: chat 15/min · scan 5/min<br/>Max scan: 50 · Daily LLM cap: 200"]
        Svc["Shared Service Layer (services.py)"]

        subgraph Pipe["LangGraph Extraction Pipeline (pipeline.py)"]
            direction TB
            Src["EmailSource Protocol<br/>FileEmailSource · future GmailEmailSource"]
            Norm["normalize_and_redact<br/>HTML strip · thread trim · PII redact · SHA-256"]
            Pre["pre_filter<br/>Drop obvious non-subscription noise"]
            Ext["classify_and_extract<br/>Gemini structured JSON (ExtractionResult)"]
            Val["validate<br/>Pydantic v2 + plausibility + cache write"]
            Rev["route_to_review<br/>multi-item · low conf · validation_failed"]
            Fin["finalize<br/>ready / non_subscription"]
            Src --> Norm --> Pre
            Pre -->|keep| Ext --> Val
            Pre -->|skip| Drop["END (0 LLM calls)"]
            Val -->|"invalid & retries left"| Ext
            Val -->|review needed| Rev
            Val -->|valid| Fin
        end

        Persist["Dedupe & Merge (persistence.py)<br/>Merchant normalize · +-2d charge dedupe<br/>Refund netting · Price-change tracking"]

        subgraph InsightsGrp["Insights Engine (insights.py)"]
            Det["Deterministic Snapshot (GET /insights)<br/>Duplicates · Failed · Price · Stale · Renewals"]
            AiIns["Cached AI Brief (POST /insights/ai)<br/>snapshot_hash cache · ungrounded check"]
            Det --> AiIns
        end

        subgraph ChatGrp["Chat Agent (chat_agent.py)"]
            Agent["LangGraph agent node<br/>Gemini + thought_signature · scope guard"]
            Tools["tools node (chat_tools.py)<br/>6 read-only SQL tools"]
            Verify["find_ungrounded_numbers()"]
            Agent <-->|tool calls| Tools
            Agent --> Verify
        end
    end

    subgraph Storage["Persistence & Local Cache"]
        DB[("PostgreSQL 16 (Alembic)<br/>subscriptions · payments · subscription_events<br/>processed_emails · review_queue")]
        ExtCache[("Extraction Cache<br/>data/cache/extractions.json")]
        InsCache[("Insights Cache<br/>data/cache/insights.json")]
    end

    subgraph External["External Services"]
        Gemini["Google Gemini API<br/>(gemini-2.5-flash)"]
        LangSmith["LangSmith Tracing<br/>(optional · observability.py)"]
    end

    UI <-->|"HTTP JSON + SSE"| API
    API --> Guard
    Guard --> Svc
    Guard --> ChatGrp
    Guard --> InsightsGrp

    Svc --> Src
    Svc -->|"SELECT ... FOR UPDATE<br/>re-enter at validate"| Val
    Fin --> Persist --> DB
    Rev --> DB
    Svc <--> DB

    Ext <-->|"(content_hash, prompt_ver, model)"| ExtCache
    Ext -.->|"cache miss & live allowed"| Gemini
    Val --> ExtCache

    Det --> DB
    AiIns <--> InsCache
    AiIns -.->|"cache miss"| Gemini

    Tools --> DB
    Agent -.-> Gemini
    Runtime -.->|"opt-in spans"| LangSmith
```

### Extraction Pipeline & Human-in-the-Loop Review Flow

```mermaid
flowchart LR
    In["RawEmail"] --> Norm["normalize_and_redact"]
    Norm --> Pre{"pre_filter<br/>keep?"}
    Pre -->|No| EndSkip["END<br/>(0 LLM calls)"]
    Pre -->|Yes| Ext["classify_and_extract<br/>(cache hit or Gemini)"]
    Ext --> Val{"validate<br/>(Pydantic + plausibility)"}
    Val -->|"errors & retries left"| Ext
    Val -->|"errors & retries exhausted"| R["route_to_review<br/>(validation_failed)"]
    Val -->|is_multi_item| R2["route_to_review<br/>(multi_item_receipt)"]
    Val -->|confidence below threshold| R3["route_to_review<br/>(low_confidence)"]
    Val -->|valid| Fin["finalize -> persistence.py<br/>-> PostgreSQL"]
    R --> Q[("review_queue")]
    R2 --> Q
    R3 --> Q
    Q -->|"POST /review/{id}/approve or /edit<br/>(human_override=True, confidence=1.0)"| Val
    Q -->|"POST /review/{id}/drop"| Dropped["Marked dropped<br/>(409 on duplicate resolve)"]
```

### Streaming SQL-Grounded Chat Flow

```mermaid
sequenceDiagram
    actor User
    participant UI as "Web Dashboard (/ui/)"
    participant API as "FastAPI /chat/stream"
    participant Agent as "LangGraph Agent"
    participant Tools as "6 SQL Tools"
    participant DB as "PostgreSQL 16"
    participant LLM as "Gemini API"

    User->>UI: Send question in chat popup
    UI->>API: POST /chat/stream (message + history)
    API->>API: Rate limit (15/min) + daily LLM budget check
    API->>Agent: Invoke agent ↔ tools graph
    Agent->>LLM: Prompt + tool declarations
    LLM-->>Agent: Tool call (with thought_signature)
    Agent-->>UI: SSE event: tool_call
    Agent->>Tools: Execute SQL tool (e.g. get_totals_per_currency)
    Tools->>DB: Read-only query
    DB-->>Tools: Rows
    Tools-->>Agent: Structured JSON result
    Agent-->>UI: SSE event: tool_result
    Agent->>LLM: Tool result + history (thought_signature preserved)
    LLM-->>Agent: Grounded final answer
    Agent->>Agent: Scope check (refuse if 0 tools) + find_ungrounded_numbers()
    Agent-->>UI: SSE events: token chunks + done
    UI-->>User: Render markdown answer + Copy button / numeric warnings
```

---

## 4. File-by-File Guide

### Core Python package (`src/reccur/`)

| File | What it does (in simple words) |
| --- | --- |
| `schemas.py` | Defines the strict **Pydantic v2** data shapes (`EmailType`, `Frequency`, `SubscriptionStatus`, `PaymentEventType`, `ExtractionItem`, `ExtractionResult`). Uses `Decimal` for money, 3-letter ISO currency codes, and conditional rules (e.g. receipts must have amount/currency, promos have no items). |
| `email_source.py` | Defines the swappable **`EmailSource`** protocol plus `RawEmail`, `GroundTruthRecord`, and `FileEmailSource` (reads `data/*/emails.jsonl`). Later, `GmailEmailSource` plugs in here without changing the rest of the pipeline. |
| `cleaning.py` | Cleans emails **before** any AI call: strips HTML/scripts/styles, trims quoted reply threads while preserving forwarded bodies, masks card/account/OTP/UPI VPAs, computes canonical SHA-256 `content_hash`, and runs the rule-based `pre_filter` that drops obvious junk. |
| `extractor.py` | Talks to **Gemini** (`google-genai`) with versioned prompts (`extract_v2`) and JSON schema output. Includes an atomic disk cache (`data/cache/extractions.json`) keyed on `(content_hash, prompt_version, model)` so prompt changes never serve stale answers. |
| `pipeline.py` | Builds the **LangGraph extraction pipeline** with 6 nodes: `normalize_and_redact`, `pre_filter`, `classify_and_extract`, `validate`, `route_to_review`, `finalize`. Handles retry-on-validation-error, `MemorySaver` checkpointing, and direct re-entry at `validate` for human-reviewed items. |
| `persistence.py` | Turns validated extractions into clean database rows: normalizes merchant names, upserts subscriptions, logs `price_change` / `cancellation` / `trial_ending` / `renewal_reminder` events, collapses receipt + bank alert charges within `±2` days, nets refunds without overwriting `last_charge_date`, and ensures idempotency. |
| `services.py` | Shared business-logic layer called by FastAPI routes, review resolution, insights, and CLI/tests so logic isn't duplicated inside route handlers. Runs transactional `SELECT ... FOR UPDATE` when resolving review queue items. |
| `insights.py` | Builds the deterministic `GET /insights` snapshot (duplicate/split-account groups, failed payments, price changes, stale subscriptions, upcoming renewals, top-2 concentration, pending review count) and the opt-in cached AI brief (`POST /insights/ai`, cached by `snapshot_hash` in `data/cache/insights.json`, verified with `find_ungrounded_numbers()`). |
| `chat_tools.py` | Defines the **6 read-only SQL tools** the chatbot uses so the LLM never guesses numbers: `list_active_subscriptions`, `get_upcoming_payments`, `get_totals_per_currency`, `find_stale_subscriptions`, `get_review_candidates`, and `get_subscription_details`. |
| `chat_agent.py` | Builds the **second LangGraph agent** (`agent ↔ tools` loop). Preserves Gemini `thought_signature` across tool calls, supports both sync (`/chat`) and SSE streaming (`/chat/stream`), enforces the off-topic scope guard (refuses if 0 SQL tools were called), and runs `find_ungrounded_numbers()` on replies. |
| `guardrails.py` | Protects public demos: per-client sliding-window rate limiters (`/chat`, `/chat/stream`, `/insights/ai`, `/scan`), `MAX_EMAILS_PER_SCAN` enforcement, and a per-UTC-day live LLM call counter (`MAX_DAILY_LIVE_LLM_CALLS`). |
| `observability.py` | Safe opt-in **LangSmith** tracing setup. Off by default (`LANGSMITH_TRACING=false`) and avoids failing the app if tracing env vars aren't configured. |
| `baselines.py` | Implements the **baseline extractors** (`regex_baseline` and `zero_shot`) used to prove the LangGraph pipeline actually beats simpler approaches. |
| `evaluation.py` | Computes detection precision/recall/F1, email-type accuracy, field-level accuracy, subscription-level exact match, cost/email, latency, validation failures, and retry recovery, and writes Markdown evaluation reports. |

### Database layer (`src/reccur/db/`)

| File | What it does |
| --- | --- |
| `models.py` | SQLAlchemy ORM definitions for the 5 PostgreSQL tables (`subscriptions`, `payments`, `subscription_events`, `processed_emails`, `review_queue`), including check constraints and unique indexes. |
| `session.py` | Creates the SQLAlchemy engine (`pool_pre_ping=True`) and session factory. Includes `normalize_database_url()` to auto-convert `postgres://` and `postgresql://` (used by Neon/RDS) into `postgresql+psycopg://`. |
| `repositories.py` | Reusable database query/write helpers (clean separation between SQL queries and business/API layers). |

### API layer (`src/reccur/api/`)

| File | What it does |
| --- | --- |
| `app.py` | FastAPI app factory & routes (`/`, `/health`, `/scan`, `/subscriptions`, `/payments/upcoming`, `/spend/summary`, `/insights`, `/insights/ai`, `/review/*`, `/chat`, `/chat/stream`). Mounts static `/ui/`. |
| `deps.py` | FastAPI dependency providers (DB sessions, settings, guardrail instances, cached services). |
| `schemas.py` | Request/response Pydantic models for the HTTP API (separate from internal extraction schemas). |

### Web UI (`src/reccur/web/`)

| File | What it does |
| --- | --- |
| `index.html` | Page layout: header, KPI cards, spend-by-currency section, insights panel, tabs (Subscriptions / Upcoming Payments / Review Queue), hamburger drawer, floating chat popup, and full-view `<dialog>`. |
| `styles.css` | Dark and light themes, responsive grid layout, donut/bar chart styles, drawer overlay, and chat popup styling. |
| `app.js` | Zero-dependency vanilla JS frontend: fetches API data, renders interactive SVG donut charts (hover tooltips + click-to-filter), CSV export, sorting, review editing, and SSE streaming chat with XSS-safe DOM rendering (no unsafe `innerHTML` injection). |

### Supporting folders & root files

| Path | What it does |
| --- | --- |
| `alembic/versions/0001_initial_schema.py` | Database migration creating all 5 PostgreSQL tables, constraints, and `UNIQUE NULLS NOT DISTINCT` index. |
| `alembic/env.py`, `alembic.ini` | Alembic migration configuration (reads `DATABASE_URL` via `session.py`). |
| `scripts/generate_synthetic_data.py` | Generates separate `train` (161 emails) and frozen `test` (81 emails) synthetic datasets with different templates, merchants, date windows, and SHA-256 manifests. |
| `scripts/run_eval.py` | CLI runner to evaluate `regex_baseline`, `zero_shot`, or `langgraph_pipeline` against `train` or frozen `test` and save reports. |
| `data/train/`, `data/test/` | Synthetic `emails.jsonl`, `labels.jsonl`, and `manifest.json` checksum files. |
| `data/cache/` | Local JSON caches (`extractions.json`, `insights.json`) — gitignored and excluded from Docker images by default. |
| `tests/` (15 test files) | Unit, Postgres, API, insights, guardrails, chat agent, review loop, persistence, pipeline, cleaning, schema, smoke, and XSS/DOM web UI tests (`test_api.py`, `test_chat_agent.py`, `test_cleaning.py`, `test_db.py`, `test_email_source.py`, `test_evaluation.py`, `test_extractor.py`, `test_guardrails.py`, `test_insights.py`, `test_persistence.py`, `test_pipeline.py`, `test_review_loop.py`, `test_schemas.py`, `test_smoke.py`, `test_web_ui.py`). |
| `Dockerfile` | Multi-stage build (`uv` builder → slim Python 3.12 runtime, non-root `appuser`, `/health` check). Runs `alembic upgrade head` automatically on startup if `RUN_MIGRATIONS=true`. |
| `docker-compose.yml` | Runs local PostgreSQL 16 by default; with `--profile app`, builds and runs the full FastAPI + `/ui/` container wired to Postgres. |
| `.dockerignore` | Excludes `.env`, `.venv`, tests, docs, caches, and Git files from Docker builds (keeps `README.md` because `pyproject.toml` references it). |
| `.env.example` | Template listing every environment variable (DB, Gemini key/model, LangSmith, guardrails) with safe defaults. |
| `pyproject.toml`, `uv.lock` | Python 3.12+ dependencies, Ruff lint/format rules, Pytest config, and locked versions for reproducible builds. |
| `.github/workflows/ci.yml` | GitHub Actions CI: Ruff lint/format, `alembic upgrade head → downgrade base → upgrade head`, and `pytest` against a live `postgres:16` service container. |

---

## 5. Database Design (5 Tables)

| Table | Purpose | Important Rules / Constraints |
| --- | --- | --- |
| `subscriptions` | One row per unique recurring subscription | `UNIQUE NULLS NOT DISTINCT (merchant, currency, plan_name, account_hint)` (PostgreSQL 15+) so rows with `NULL` plan/account hints still deduplicate. Amount `> 0` if present. |
| `payments` | Every charge, refund, failed payment, or adjustment | `UNIQUE (source_email_id, item_index)` so multi-item receipts save cleanly after review. Refunds are stored **positive** and subtracted by code; refunds never overwrite `last_charge_date`. |
| `subscription_events` | Audit trail & price history (`price_change`, `trial_ending`, `cancellation`, `renewal_reminder`) | Keeps `old_amount` and `new_amount` whenever a subscription price changes. |
| `processed_emails` | Tracks every email already processed | Primary key `email_id` + indexed SHA-256 `content_hash` + `pipeline_version` so forwards/duplicates are caught and prompt upgrades allow safe reprocessing. |
| `review_queue` | Items needing human review (`low_confidence`, `validation_failed`, `multi_item_receipt`) | `UNIQUE (email_id)` prevents duplicate queue rows; `extracted_json` stores a JSONB list of items so multi-item receipts can be edited individually. |

---

## 6. Environment Variables & Guardrails

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+psycopg://reccur:reccur@localhost:5432/reccur` | DB connection string (`postgres://` and `postgresql://` auto-normalized to `postgresql+psycopg://`) |
| `GOOGLE_API_KEY` | *(empty)* | Gemini API key (or `GEMINI_API_KEY`) |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Model used for extraction, insights brief, and chat |
| `RUN_MIGRATIONS` | `true` (in Docker) | Runs `alembic upgrade head` automatically when container starts |
| `MAX_EMAILS_PER_SCAN` | `50` | Caps emails processed per `/scan` call |
| `RATE_LIMIT_CHAT_PER_MIN` | `15` | Per-client sliding-window limit on `/chat`, `/chat/stream`, `/insights/ai` |
| `RATE_LIMIT_SCAN_PER_MIN` | `5` | Per-client sliding-window limit on `/scan` |
| `MAX_DAILY_LIVE_LLM_CALLS` | `200` | Daily UTC cap on live Gemini calls |
| `LANGSMITH_TRACING` | `false` | Enables optional LangSmith tracing when `true` + `LANGSMITH_API_KEY` set |

---

## 7. Evaluation Results & Honest Limitations

Full numbers: [docs/eval-report.md](eval-report.md)

| System | Split | N | Precision | Recall | F1 | Type Acc | Sub Acc | Amount | Currency | `event_date` | `next_renewal_date` | Est. Cost/Email |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `regex_baseline` | `test` | 81 | 100.0% | 100.0% | 100.0% | 74.1% | 32.1% | 86.2% | 94.8% | 94.8% | 25.9% | `$0.00000` |
| **`langgraph_pipeline (extract_v2)`** | **`test`** | **81** | **100.0%** | **100.0%** | **100.0%** | **87.7%** | **60.5%** | **96.6%** | **100.0%** | **100.0%** | **100.0%** | **`$0.00039`** |

**Honest limitations to mention yourself (interviewers love this):**
- **Synthetic data is cleaner than real Gmail:** real inbox traffic will produce lower precision/recall than 100%.
- **The `account_hint` split in frozen `test`:** the test receipt template included a random card last-4 (e.g. `HDFC-5504`) alongside the named hint (`3058`). Gemini extracted the card last-4 on receipts and the named hint on reminders/refunds, causing `receipt` `Sub Exact` to score `5.0%` and splitting the same plan into duplicate rows. Left untouched to keep the frozen test split honest.
- **No FX conversion:** totals, charts, and insights stay strictly grouped per currency (`INR`, `USD`, `EUR`).
- **Currency-less cancellation fallback:** an amount-less cancellation with no currency falls back to `USD` if no existing subscription matches.
- **Zero-shot baseline was only a 4-email sample:** full 81-email zero-shot test run wasn't executed to save free-tier Gemini quota.
- **Pre-filter `promo` mapping:** the pre-filter drops 25/81 test emails with 0 LLM calls; dropped `promo` emails map to `other` in the eval harness, lowering raw `promo` type accuracy while keeping **100.0%** detection P/R/F1 and **100.0%** type accuracy on every positive class.

---

## 8. Commands Cheat Sheet (Local & Docker)

### Local development
```powershell
# 1. Copy env file and add GOOGLE_API_KEY (optional for cached demo)
Copy-Item .env.example .env

# 2. Start only PostgreSQL 16 in Docker
docker compose up -d

# 3. Install dependencies and run migrations
uv sync --dev
uv run alembic upgrade head

# 4. Run the FastAPI server + /ui/ dashboard (single server)
uv run uvicorn reccur.api:app --reload
# Dashboard: http://127.0.0.1:8000/ui/
# Swagger:   http://127.0.0.1:8000/docs
```

### Quality checks, tests & evaluation
```powershell
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run python scripts/run_eval.py --split train --system regex
```

### Docker commands
```powershell
# Start ONLY Postgres
docker compose up -d

# Build and start FULL stack (Postgres + FastAPI + /ui/)
docker compose --profile app up -d --build

# Check running containers & health
docker compose ps

# View app logs (watch migrations + uvicorn startup)
docker compose --profile app logs -f app

# Rebuild after code changes
docker compose --profile app up -d --build app

# Stop containers (keeps Postgres volume data)
docker compose --profile app down

# Stop AND wipe Postgres volume (fresh empty database)
docker compose --profile app down -v

# Standalone Docker build (for cloud deployment, amd64 for AWS Fargate)
docker build --platform linux/amd64 -t reccur:latest .

# Run standalone container against an external DB (like Neon)
docker run --rm -p 8000:8000 --env-file .env reccur:latest
```

---

## 9. AWS Deployment Steps (Summary)

Full commands & teardown checklist: [docs/deploy-aws.md](deploy-aws.md)

> **Why not AWS App Runner?** App Runner entered maintenance mode and stopped accepting new customers on April 30, 2026.

### Option A — Managed (AWS-recommended): ECR + ECS Express Mode + Neon Postgres
1. **Create a Postgres 16 database** on [Neon](https://neon.tech) (free tier) or RDS `db.t4g.micro`. Copy the URL (keep `?sslmode=require` — `normalize_database_url()` converts it to `postgresql+psycopg://` automatically).
2. **Create an ECR repository** (`aws ecr create-repository --repository-name reccur --region ap-south-1`).
3. **Log Docker in to ECR**, build for `linux/amd64`, and push:
   ```powershell
   aws ecr get-login-password --region ap-south-1 | docker login --username AWS --password-stdin <ACCOUNT_ID>.dkr.ecr.ap-south-1.amazonaws.com
   docker build --platform linux/amd64 -t <ACCOUNT_ID>.dkr.ecr.ap-south-1.amazonaws.com/reccur:latest .
   docker push <ACCOUNT_ID>.dkr.ecr.ap-south-1.amazonaws.com/reccur:latest
   ```
4. **Create an ECS Express Mode service** in AWS Console:
   - Image: `<ACCOUNT_ID>.dkr.ecr.ap-south-1.amazonaws.com/reccur:latest`
   - Container port: `8000`, health check path: `/health`
   - Compute: `0.25 vCPU / 0.5 GB` (or `0.5 vCPU / 1 GB`)
   - Secrets/Env: `DATABASE_URL` and `GOOGLE_API_KEY` via **Secrets Manager**, plus `GEMINI_MODEL`, `RUN_MIGRATIONS=true`, and guardrail vars (`MAX_EMAILS_PER_SCAN`, `RATE_LIMIT_CHAT_PER_MIN`, `RATE_LIMIT_SCAN_PER_MIN`, `MAX_DAILY_LIVE_LLM_CALLS`).
5. ECS automatically runs `alembic upgrade head`, verifies `/health`, and serves HTTPS on `*.on.aws`.

*Cost note:* Express Mode uses Fargate + an Application Load Balancer (~$16–20/mo base).

### Lower-cost alternatives
- **Option B — EC2 + Docker Compose** (lowest cost / Free Tier): launch Ubuntu 24.04 `t2.micro`/`t3.micro`, install Docker, clone repo, create `.env`, run `docker compose --profile app up -d --build`, put Caddy/nginx in front for HTTPS.
- **Option C — Amazon Lightsail Container Service** (flat ~$7/mo): pair with free-tier Neon Postgres, push image with `aws lightsail push-container-image`, expose port `8000` with health check `/health`.

---

## 10. Interview Prep — Questions & Strong Answers

### 1. "Walk me through your project in 60 seconds."
> "Reccur is an end-to-end agentic subscription tracker built with LangGraph, Gemini, Pydantic v2, FastAPI, and PostgreSQL. It ingests billing emails through a swappable `EmailSource` interface, cleans and redacts PII before calling any LLM, drops obvious noise with a pre-filter, extracts structured data via Gemini with Pydantic validation and a retry loop, deduplicates charges idempotently in Postgres, and sends ambiguous or multi-item receipts to a human review queue. On top of that, FastAPI serves a zero-dependency web dashboard with interactive SVG charts, deterministic insights with a cached AI brief, and a streaming SQL-grounded chat assistant."

### 2. "Why did you use LangGraph instead of a single LLM call?"
> "Because real email processing needs **branching, retries, checkpointing, and human-in-the-loop re-entry**. With LangGraph, non-billing emails exit early after `pre_filter` with zero LLM calls, invalid JSON retries `classify_and_extract` with the exact Pydantic error message, uncertain or multi-item emails branch to `route_to_review`, and when a human resolves a review item the graph re-enters directly at `validate` without re-calling Gemini. And for the chat agent, LangGraph cleanly models the `agent ↔ tools` loop."

### 3. "Why not just use regex?"
> "I actually built a `regex_baseline` to test that! On the frozen 81-email test set, regex only got **32.1%** subscription-level accuracy and **25.9%** `next_renewal_date` accuracy (and 74.1% email type accuracy). The LangGraph pipeline jumped to **60.5%** subscription accuracy, **96.6%** amount accuracy, **100%** currency, **100%** `event_date`, and **100%** `next_renewal_date` — for about `$0.00039` per email on paid-tier pricing."

### 4. "How do you prevent the chatbot from hallucinating numbers?"
> "Three layers: (1) All math happens in PostgreSQL/Python inside the **6 SQL tools** (`chat_tools.py`) — the LLM never sums raw rows in its head. (2) A **scope guard** in `chat_agent.py` refuses off-topic requests if zero SQL tools were called. (3) After generating an answer, **`find_ungrounded_numbers()`** checks numbers in the reply against the numbers returned by tool results and warns the user if any number doesn't match."

### 5. "How do you handle duplicate emails and double-charging?"
> "At three levels:
> - **Email level:** `processed_emails` stores `email_id` (PK) and SHA-256 `content_hash` (catches forwarded copies).
> - **Subscription level:** `subscriptions` has `UNIQUE NULLS NOT DISTINCT (merchant, currency, plan_name, account_hint)` — never matching on amount, so price changes update the existing row and record a `price_change` event instead of creating a duplicate.
> - **Charge level:** `persistence.py` collapses a merchant receipt and a bank/UPI alert for the same `(subscription_id, amount, currency)` within `±2` days into one payment."

### 6. "Why `UNIQUE NULLS NOT DISTINCT`?"
> "In standard SQL, `NULL != NULL`, so a normal `UNIQUE` constraint treats two rows with `plan_name = NULL` and `account_hint = NULL` as different and lets duplicates sneak in. PostgreSQL 15+ supports `UNIQUE NULLS NOT DISTINCT`, which enforces uniqueness even when optional fields are `NULL`."

### 7. "How are refunds handled?"
> "Refunds are stored as **positive** `Decimal` amounts with `event_type = 'refund'`. The sign lives in `event_type`, not in a negative number — code subtracts refunds when computing net spend, and refunds never overwrite `last_charge_date`."

### 8. "How do multi-item receipts and human-in-the-loop review work?"
> "If a receipt bundles multiple subscriptions, Gemini sets `is_multi_item=True` and the pipeline sends the email to `review_queue` instead of guessing. In the UI, the user edits/keeps/drops each line item. The API wraps the resolve in a single DB transaction using `SELECT ... FOR UPDATE` (returning `409 Conflict` if someone submits twice), re-enters LangGraph at the `validate` node with `human_override=True` and `confidence=1.0`, and persists each item under `UNIQUE (source_email_id, item_index)`."

### 9. "How do you protect user privacy before calling an LLM?"
> "`cleaning.py` runs deterministically **before** Gemini is ever called. It strips HTML/scripts, cuts quoted threads, and masks card numbers, account numbers, OTPs, and UPI VPAs. The `pre_filter` also drops 88.7% of training negatives before they ever leave the server."

### 10. "What is `thought_signature` and why did you preserve it?"
> "Gemini reasoning/tool-calling models attach a `thought_signature` metadata token to tool-call responses. When feeding tool results back to Gemini on the next turn of the `agent ↔ tools` loop, dropping that signature causes API errors or breaks multi-step reasoning — so `chat_agent.py` explicitly preserves it across turns."

### 11. "How did you evaluate honestly without overfitting your prompt?"
> "Train (161) and test (81) were generated with **separate templates, merchant/plan pools, date windows, and random seeds**, with SHA-256 checksums in `manifest.json`. I only tuned `extract_v1 → extract_v2` on `train`, then ran the frozen `test` split once without further changes."

### 12. "What was the most interesting bug or limitation you discovered?"
> "On the frozen test set, `receipt` `Sub Exact` dropped to `5.0%` because the synthetic receipt template included a random card last-4 (`HDFC-5504`) alongside the fixed `account_hint` (`3058`). Gemini extracted the card last-4 on receipts and the named hint on reminders/refunds, splitting the same subscription into two rows. I documented it honestly and left the frozen test set untouched — and our `insights.py` actually surfaces those duplicate/split-account groups in the dashboard!"

### 13. "How do you control LLM cost and prevent abuse on a public demo?"
> "Four ways: (1) `pre_filter` drops obvious non-subscription emails before calling Gemini. (2) Disk caches key extractions on `(content_hash, prompt_version, model)` and AI insight briefs on `snapshot_hash`, giving `0` API calls on repeats. (3) `guardrails.py` enforces per-client sliding-window rate limits (`chat: 15/min`, `scan: 5/min`), `MAX_EMAILS_PER_SCAN=50`, and `MAX_DAILY_LIVE_LLM_CALLS=200`. (4) Demo mode defaults to `allow_live_calls=false` using cached outputs."

### 14. "Why drop Streamlit and build a vanilla HTML/CSS/JS UI?"
> "Two reasons: (1) Streamlit re-runs the whole script on every click, which made interactive SVG charts, hover tooltips, SSE streaming chat popups, and drawer controls clunky. (2) Serving static `/ui/` straight from FastAPI cuts deployment down to a **single container** with zero Node.js build step and zero extra runtime dependencies, while `tests/test_web_ui.py` enforces XSS-safe DOM-only rendering."

### 15. "How would you evolve this into a real multi-user production app?"
> "First, add `GmailEmailSource` behind the existing `EmailSource` protocol using OAuth 2.0 `gmail.readonly` and incremental `historyId` sync. Then add user auth and `user_id` scoping (or Row-Level Security) on every Postgres table, move rate limits and daily budgets from in-memory to Redis, swap the `MemorySaver` checkpointer for Postgres checkpointing, replace local JSON caches with Postgres/S3, and run scans asynchronously on a worker queue."
