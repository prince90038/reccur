# Reccur

An end-to-end agentic subscription and payment tracker built with **LangGraph**, **Gemini**, **Pydantic v2**, **FastAPI**, **PostgreSQL 16**, and a zero-dependency **HTML/CSS/JS web dashboard** served straight by FastAPI.

Reccur ingests billing emails (synthetic JSONL datasets now; Gmail OAuth behind the same `EmailSource` interface later), extracts structured subscription records with validation and retry loops, deduplicates charges and price changes idempotently in PostgreSQL, routes ambiguous items to a human-in-the-loop review queue, computes deterministic insights with an auto-cached AI summary, and provides a streaming SQL-grounded chat assistant.

---

## Demo

![Reccur Demo Walkthrough](docs/images/demo.gif)

| Dashboard & Interactive Charts | Donut Hover & Tooltip |
| :---: | :---: |
| ![Dashboard overview](docs/images/dashboard-overview.png) | ![Interactive donut hover](docs/images/donut-hover.png) |

| AI Insights & Review Queue | Floating AI Chat Popup |
| :---: | :---: |
| ![AI insights and review queue](docs/images/review-queue.png) | ![Floating chat popup](docs/images/chat-popup.png) |

<details>
<summary>Hamburger Drawer (Demo Dataset Controls)</summary>

![Hamburger drawer open](docs/images/drawer-open.png)

</details>

---

## Architecture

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
            Val -->|invalid & retries left| Ext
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

**6 SQL chat tools (`chat_tools.py`):** `list_active_subscriptions`, `get_upcoming_payments`, `get_totals_per_currency`, `find_stale_subscriptions`, `get_review_candidates`, `get_subscription_details`.

**5 PostgreSQL tables (`db/models.py`):** `subscriptions`, `payments`, `subscription_events`, `processed_emails`, `review_queue`.

### Key Engineering Decisions

- **Source-agnostic ingestion (`EmailSource` protocol):** `FileEmailSource` reads `emails.jsonl` splits; `GmailEmailSource` drops in behind the same interface without touching downstream code.
- **Deterministic cleaning before any LLM call:** strips HTML/styles/scripts, truncates quoted replies while keeping forwarded bodies, redacts card/account/OTP/UPI VPAs, computes canonical SHA-256 `content_hash`, and pre-filters obvious non-subscription noise (100% recall on training positives; 88.7% of training negatives dropped before any API call).
- **Versioned structured extraction + atomic cache:** Gemini `gemini-2.5-flash` outputs JSON matching Pydantic v2 `ExtractionResult` (`Decimal` money, ISO 4217 currency, `EmailType`-conditional validators), cached on `(content_hash, prompt_version, model)`.
- **Database-enforced idempotency:**
  - `subscriptions`: `UNIQUE NULLS NOT DISTINCT (merchant, currency, plan_name, account_hint)` (PostgreSQL 15+) so rows with `NULL` plan/account hints still deduplicate.
  - `payments`: `UNIQUE (source_email_id, item_index)` so multi-item receipts persist cleanly once reviewed.
  - Charge-level dedupe collapses a receipt and a bank/UPI alert for the same `(subscription_id, amount, currency)` within ±2 days.
  - Refunds are stored as positive amounts, net against charges, and never overwrite `last_charge_date`.
- **Transactional human-in-the-loop review:** resolving a multi-item receipt uses `SELECT ... FOR UPDATE` inside a single transaction, re-enters the LangGraph pipeline at the `validate` node (`confidence=1.0`, `human_override=True`), and returns `409 Conflict` on duplicate submits.
- **Zero-dependency web UI (served at `/ui/`):** single-server deployment with collapsible hamburger drawer, interactive hover/click SVG donut charts & animated spend bars, dark/light themes, CSV export, sortable columns, due-in countdown pills, and XSS-safe DOM-only rendering (enforced by `tests/test_web_ui.py`).
- **Deterministic insights + cached AI brief:** `GET /insights` runs pure SQL/Python checks (duplicate/split-account groups, failed payments, price changes, stale subscriptions, upcoming renewals, spend concentration, pending review). `POST /insights/ai` generates a concise bulleted summary cached by `snapshot_hash` (`0` LLM calls on repeat loads) and verifies numbers with `find_ungrounded_numbers()`.
- **Grounded streaming chat with guardrails:** custom `agent ↔ tools` LangGraph loop over 6 plain-Python SQL tools with `thought_signature` preservation, post-response `find_ungrounded_numbers()` verification, and code-level refusal when no SQL tools are called.
- **Observability & public-demo safety:** optional LangSmith tracing (`observability.py`), per-client sliding-window rate limits on `/chat`, `/chat/stream`, `/insights/ai`, and `/scan`, `MAX_EMAILS_PER_SCAN` enforcement, and a per-UTC-day live LLM call budget cap (`guardrails.py`).

---

## Evaluation Results

Train and test splits were generated with **separate templates, merchant/plan pools, date windows, and seeds** (`161` train, `81` frozen test with SHA-256 checksums in `data/test/manifest.json`). Prompt tuning (`extract_v1 → extract_v2`) was performed on `train` only; the frozen `test` split was run once without further tuning.

Full report: [docs/eval-report.md](docs/eval-report.md)

| System | Split | N | Precision | Recall | F1 | Type Acc | Sub Acc | Amount | Currency | Freq | `event_date` | `next_renewal_date` | Est. Cost/Email* |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `regex_baseline` | `train` | 161 | 100.0% | 100.0% | 100.0% | 93.8% | 32.9% | 86.7% | 95.6% | 92.0% | 81.4% | 15.0% | `$0.00000` |
| `regex_baseline` | `test` | 81 | 100.0% | 100.0% | 100.0% | 74.1% | 32.1% | 86.2% | 94.8% | 74.1% | 94.8% | 25.9% | `$0.00000` |
| **`langgraph_pipeline (extract_v2)`** | **`test`** | **81** | **100.0%** | **100.0%** | **100.0%** | **87.7%**† | **60.5%** | **96.6%** | **100.0%** | **82.8%** | **100.0%** | **100.0%** | **`$0.00039`** |

\* *Paid-tier reference estimate for `gemini-2.5-flash` ($0.30/1M input, $2.50/1M output); free-tier actual cost is `$0.00`.*  
† *Every positive class hit **100.0%** `Type Acc`. Pre-filter dropped 25/81 test emails with 0 LLM calls; filtered `promo` emails map to `other` in the eval harness, lowering raw `promo` type accuracy while keeping 100.0% detection P/R/F1.*

---

## Known Limitations (Honest Notes)

- **Synthetic data is optimistic:** templated emails are cleaner than real inbox traffic, so detection P/R/F1 is higher than what real Gmail will yield.
- **`account_hint` split on synthetic receipts:** the frozen `test` receipt template included a random card last-4 number alongside the fixed `account_hint` (e.g., `HDFC-5504` vs `3058`). Gemini extracted the card last-4 on receipts and the named hint on reminders/refunds, causing `receipt` `Sub Exact` to score `5.0%` and creating duplicate subscription rows for the same plan. Left untouched to preserve the frozen eval split.
- **No FX conversion:** totals, charts, and insights are grouped strictly per currency (`INR`, `USD`, `EUR`).
- **Currency-less cancellations:** an amount-less cancellation without currency currently falls back to `USD` if no existing subscription matches.
- **Full 81-email `zero_shot` test baseline:** only a matched 4-email `train` comparison (`docs/eval-report-sample.md`) was run against `baseline_zero_shot_v1` to conserve free-tier Gemini quota.

---

## Quick Start

### 1. Prerequisites
- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Docker Desktop (for local PostgreSQL 16)
- Optional: `GOOGLE_API_KEY` or `GEMINI_API_KEY` in `.env` (cached extraction responses let you demo `test` with **0 API calls**)

### 2. Configure & start Postgres
```powershell
Copy-Item .env.example .env
docker compose up -d
uv sync --dev
uv run alembic upgrade head
```

### 3. Run the app (single server)
```powershell
uv run uvicorn reccur.api:app --reload
```
- **Dashboard:** `http://127.0.0.1:8000` (redirects to `/ui/`)
- **Swagger API Docs:** `http://127.0.0.1:8000/docs`

Open the hamburger menu (**☰**) in the top-left, keep **Allow live AI analysis** off, select **Test sample**, and click **Load Demo Dataset** to populate subscriptions, interactive spend charts, upcoming payments, deterministic insights, and the review queue using cached responses (**0 extraction API calls**).

*(Optional: enable LangSmith tracing by setting `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` in `.env`.)*

### 3b. Run the full stack in Docker (optional)
```powershell
docker compose --profile app up -d --build
```
The container runs `alembic upgrade head` automatically on startup and serves both the API and `/ui/` dashboard on port `8000`. For cloud deployment, see [AWS Deployment Guide](docs/deploy-aws.md).

### 4. Run checks & tests
```powershell
uv run ruff check .
uv run ruff format --check .
uv run pytest
```
CI (`.github/workflows/ci.yml`) runs Ruff lint/format, `alembic upgrade head → downgrade base → upgrade head`, and the full `pytest` suite (**122 tests**) against a real `postgres:16` service container on every push.

---

## API Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/` | Redirects to `/ui/` |
| `GET` | `/health` | Service health check |
| `POST` | `/scan` | Scan a dataset split (`limit` 1–50, optional `reset_existing`, `allow_live_calls`) |
| `GET` | `/subscriptions` | List subscriptions (optional `?status=active\|cancelled\|stale`) |
| `GET` | `/payments/upcoming` | Active renewals within `?days=30` (optional `?as_of=YYYY-MM-DD`) |
| `GET` | `/spend/summary` | Monthly/yearly recurring & net spend grouped per currency |
| `GET` | `/insights` | Deterministic SQL alerts, duplicates, stale items, and facts (0 LLM calls) |
| `POST` | `/insights/ai` | Cached AI brief validated against snapshot facts (`force_refresh` optional) |
| `GET` | `/review` | List review queue items (optional `?resolved=false\|true`) |
| `POST` | `/review/{id}/approve` | Approve stored extraction via `validate`-node re-entry |
| `POST` | `/review/{id}/edit` | Keep/edit/drop items for a multi-item receipt (`409` if already resolved) |
| `POST` | `/review/{id}/drop` | Mark a review item dropped |
| `POST` | `/chat` | Grounded Q&A over 6 SQL tools (returns `answer`, `tool_calls`, `ungrounded_numbers`) |
| `POST` | `/chat/stream` | SSE streaming version emitting `tool_call`, `tool_result`, `token`, `done` |

---

## Project Layout

```text
src/reccur/
├── schemas.py        # Pydantic v2 enums & conditional extraction schemas
├── email_source.py   # EmailSource protocol, RawEmail, GroundTruthRecord, FileEmailSource
├── cleaning.py       # HTML stripping, thread truncation, redaction, content hash, pre-filter
├── extractor.py      # Versioned Gemini structured-output extractor & atomic disk cache
├── pipeline.py       # LangGraph extraction pipeline, retry loop, checkpointer, validate re-entry
├── persistence.py    # Merchant normalization, ±2-day charge dedupe, refund netting, idempotency
├── baselines.py      # Regex and zero-shot baseline extractors
├── evaluation.py     # Detection, field, subscription, cost/latency, retry metrics & reports
├── services.py       # Shared business logic (used by FastAPI, review loop, insights, chat tools)
├── insights.py       # Deterministic insights snapshot & cached AI brief generator
├── guardrails.py     # Rate limiters, daily live LLM call budget, scan limit config
├── observability.py  # Safe opt-in LangSmith tracing setup
├── chat_tools.py     # 6 SQL-backed tool functions
├── chat_agent.py     # Custom LangGraph tool-calling agent (sync + SSE streaming + scope guard)
├── db/               # SQLAlchemy models, session helper, PostgreSQL repositories
├── api/              # FastAPI app, deps, schemas, routes
└── web/              # Zero-dependency HTML/CSS/JS dashboard & floating streaming chat popup
alembic/              # Database migrations (0001_initial_schema.py)
data/                 # Synthetic train (161) and frozen test (81) JSONL splits
scripts/              # Synthetic data generator and evaluation runner
tests/                # 123 unit + Postgres + API + insights + guardrails + web UI tests
docs/                 # Project plan, implementation plan, evaluation reports
```

## Status & Docs

- **Completed:** Phases 0–13 (setup, schemas, synthetic data, Postgres/Alembic + CI, cleaning, Gemini extraction + cache, LangGraph pipeline, dedupe/merge, evaluation, FastAPI, review loop, streaming SQL chat agent, built-in HTML/CSS/JS web dashboard with interactive charts & insights, LangSmith tracing, rate limits/budget/scope guardrails, Docker, AWS ECS + Neon deployment, demo GIF/screenshots, and README).
- **Optional next:** Phase 14 (Gmail OAuth behind `EmailSource`).
- [Project Plan](docs/project-plan.md) · [Implementation Plan](docs/implementation-plan.md) · [Evaluation Report](docs/eval-report.md) · [AWS Deployment](docs/deploy-aws.md)
