# Reccur — Subscription & Payment Tracker: Project Plan

An AI agent built with LangGraph, Gemini, FastAPI, PostgreSQL and Streamlit that detects recurring subscriptions from billing emails, tracks renewals, and answers questions in natural language. Plan for Prince Chauhan, December 2026.

## 1. Goals

- Build a resume-grade GenAI project that shows an end-to-end pipeline, not just a chatbot.
- Measure quality with a labelled evaluation set (precision and recall), not vibes.
- Keep it deployable to AWS, GCP or Azure with Docker.
- Start on synthetic emails. Add real Gmail only as an optional last phase.

## 2. Scope

**In scope (MVP)**

- Synthetic email dataset with ground-truth labels
- LangGraph extraction pipeline with Pydantic validation
- PostgreSQL storage of subscriptions and payments
- FastAPI backend
- Streamlit dashboard and tool-based chatbot
- Evaluation harness with metrics report

**Out of scope for MVP**

- Real Gmail OAuth (Phase 5, optional)
- Scheduled scanning and incremental sync (Phase 5, optional)
- Bundled multi-item receipts: the pipeline flags them and routes them to the review queue
- FX conversion: totals are reported per currency
- Cancellation detection beyond a simple heuristic
- Multi-user auth, billing, mobile app

## 3. Architecture

- **EmailSource interface:** `FileEmailSource` now, `GmailEmailSource` later. The rest of the system never knows the difference.
- **Pipeline (LangGraph):** normalize and redact, pre-filter, classify and extract, validate, dedupe and merge, persist.
- **Backend (FastAPI):** endpoints to run a scan, list subscriptions, list upcoming payments, get spend summary, and chat.
- **Database (PostgreSQL):** subscriptions, payments, subscription events, processed emails, review queue.
- **UI (Streamlit):** dashboard tab, review queue tab, chat tab (calls FastAPI over HTTP).
- **Chat agent:** a second LangGraph agent that calls tools backed by SQL. Numbers are always computed by code, never by the LLM.

## 4. LangGraph Pipeline Design

**State:** email, filter result, email type, extracted fields, validation errors, retry count, confidence, merge decision.

**Nodes**

1. **Normalize and redact:** strip HTML, truncate long threads, compute a content hash, and mask card and account numbers before any LLM call.
2. **Pre-filter:** cheap sender and keyword rules to drop obvious noise.
3. **Classify and extract (one Gemini call):** returns the email type (receipt, renewal reminder, trial ending, payment failed, refund, cancellation, price change, promo, other) and a Pydantic model with merchant, plan name, account hint, amount, currency, billing frequency, event date, next renewal date and confidence. One call keeps cost and latency down. Any local response cache is keyed on `(content_hash, prompt_version, model)`, so prompt edits in Week 3 never serve stale responses. Split it into two calls only if the eval shows classification errors hurting extraction. A receipt with several line items is flagged and routed to the review queue.
4. **Validate:** schema checks and plausibility checks (amount greater than zero when present, because the sign lives in `event_type` and a refund is stored as a positive amount that code subtracts, never as a negative one; date not far in the future; known currency).
5. **Retry or repair:** on validation failure, re-prompt once with the errors. If it still fails, route to the review queue.
6. **Dedupe and merge:** match a subscription on the exact tuple `(merchant, currency, plan_name, account_hint)` (normalised), never on amount. An amount change updates the subscription and writes a `price_change` event. At charge level, a receipt and a bank or UPI alert for the same merchant, currency and amount within 2 days count as one payment.
7. **Persist:** idempotent upsert keyed on `email_id` and `content_hash` (and `(source_email_id, item_index)` on `payments` so resolved multi-item receipts can persist multiple charges cleanly).

**Routing:** low confidence goes to the review queue. Non-billing emails exit early. Use a LangGraph checkpointer so runs can be inspected and resumed.

**Review resolution:** the user approves or edits an item in Streamlit, and the API re-enters the graph at the validate node with the corrected fields (confidence set to 1, source marked as human), then runs dedupe and persist. For a multi-item receipt the user submits a list of corrected items, keeping, editing or dropping each one, and every kept item runs through validate, dedupe and persist on its own. The review row is marked resolved only after all of them persist (inside one database transaction).

## 5. Data Model

- **subscriptions:** `id`, `merchant` (normalised), `display_name`, `plan_name`, `account_hint` (plan id or redacted card last 4), `currency`, `amount` (current), `frequency` (`weekly`, `monthly`, `quarterly`, `yearly`, `one_time`, `unknown`), `status` (`active`, `cancelled`, `stale`), `first_seen`, `last_charge_date`, `next_renewal_date`. Unique on `(merchant, currency, plan_name, account_hint)` declared `UNIQUE NULLS NOT DISTINCT` (PostgreSQL 15+), so two rows with empty plan and account hints still conflict.
- **payments:** `id`, `subscription_id`, `event_type` (`charge`, `refund`, `failed`, `adjustment`), `amount`, `currency`, `occurred_on`, `source_email_id`, `item_index`. Unique on `(source_email_id, item_index)` (never a bare unique on `source_email_id`, so resolved multi-item receipts work). Only successful charges, net of refunds, feed totals and `last_charge_date` (refunds never overwrite `last_charge_date`).
- **subscription_events:** `id`, `subscription_id`, `event_type` (`price_change`, `trial_ending`, `cancellation`, `renewal_reminder`), `old_amount`, `new_amount`, `occurred_on`, `source_email_id`. This is the price history and audit trail.
- **processed_emails:** `email_id`, `content_hash`, `pipeline_version`, `processed_at`, `classification`, `outcome`, `error_message`. The hash catches forwarded duplicates with different ids. The pipeline version allows safe reprocessing after prompt changes.
- **review_queue:** `id`, `email_id` (unique, so re-runs never create a second row for the same email), `extracted_json` (a list of items), `reason` (`low_confidence`, `validation_failed`, `multi_item_receipt`), `resolved`, `resolved_by`.

## 6. Chatbot Tools

- `list_active_subscriptions()`
- `get_upcoming_payments(days)`
- `monthly_total()` and `yearly_total()`: grouped per currency, for example INR and USD separately. No FX conversion in the MVP.
- `find_stale_subscriptions()`: an expected charge is missing beyond 1.5 times the billing cycle, which points to a failed payment, a silent cancellation or a missed email.
- `get_review_candidates()`: subscriptions worth a second look because of a recent price increase, a long-running active charge, or high annual spend. Email alone cannot prove a subscription is unused, so the app surfaces candidates and the user decides.
- `get_subscription_details(name)` including price history.

The agent only answers from tool results. If it cannot answer from the data, it says so.

## 7. Evaluation Plan

- Build 150 to 300 synthetic emails with a ground-truth file. Generate the test split separately, with different templates and seeds, and freeze it before any prompt tuning.
- **Positives (subscription lifecycle):** receipts, autopay and mandate bank alerts for a subscription charge, renewal reminders, trial ending, payment failed, refund, cancellation, price change.
- **Hard negatives:** unrelated bank alerts (ATM withdrawal, salary credit, P2P transfer, OTP), one-time e-commerce orders, promos that mention prices, newsletters that mention subscribe or unsubscribe.
- **Other hard cases:** duplicates, forwarded threads, HTML clutter, mixed currencies (INR, USD), UPI autopay and app-store receipts.
- **Baselines:** a rule-based regex extractor, and Gemini zero-shot with no validation or retry (using its own `prompt_version` so it never collides with the main pipeline cache). The LangGraph pipeline has to beat both to justify itself.
- **Metrics:**
  - Detection precision and recall (is this a subscription-lifecycle email?)
  - Field-level accuracy (merchant, amount, currency, frequency, dates)
  - Subscription-level accuracy after merge
  - Cost and latency per email, plus retry recovery rate
- Tune prompts on the training half only, then report once on the frozen test half.
- Record results in the README and re-run on every prompt change.
- **Caveat to state honestly:** synthetic data is cleaner than real email, so reported accuracy is optimistic.

## 8. Timeline (about 5 weeks, part-time)

**Week 1: Data and foundations**

- Repo setup, Docker Compose with Postgres, linting and CI
- Pydantic schemas and DB schema with migrations
- Synthetic email generator and ground-truth labels, with train and frozen test splits generated separately
- `EmailSource` interface and `FileEmailSource`

**Week 2: Pipeline**

- LangGraph nodes: normalize and redact, pre-filter, classify and extract, validate, retry
- Dedupe and merge logic with charge-level dedupe, idempotent persistence
- First end-to-end run on the dataset

**Week 3: Evaluation and quality**

- Eval harness with rule-based and zero-shot baselines, and a metrics report
- Prompt iteration based on error analysis (training split only)
- Review queue with the resolve-and-reprocess loop

**Week 4: API, chatbot and dashboard**

- FastAPI endpoints
- Chat agent with SQL-backed tools
- Streamlit dashboard: active subscriptions, upcoming payments, spend charts, review queue

**Week 5: Polish and deployment**

- Tracing with LangSmith
- Deploy to GCP: Cloud Run for the API and Streamlit, a free-tier Neon Postgres for the database. Cloud SQL has no always-free tier, so use it only for a short demo window if at all.
- README with architecture diagram, eval results and demo GIF
- Publish verified frozen test results (re-run only if the pipeline changes)

**Optional Phase 5: Real Gmail**

- `GmailEmailSource` using OAuth 2.0 with `gmail.readonly`, testing mode, own account only
- Redaction of card and account numbers before any LLM call
- Incremental sync using `historyId`
- Scheduled scan job
- Keep synthetic mode as the public demo

## 9. Tech Decisions

- **Python 3.12, uv** for dependency management
- **LangGraph** for orchestration and checkpointing
- **Gemini** with structured output (JSON schema) for extraction
- **Pydantic v2** for all schemas and validation
- **PostgreSQL 16** (15 or later is required for `NULLS NOT DISTINCT`) with **SQLAlchemy and Alembic**
- **FastAPI** for the backend, **Streamlit** for the UI
- **pytest** for unit tests and the eval run
- **LangSmith** for tracing, **Docker Compose** locally, **GCP Cloud Run and Neon Postgres** for deployment

## 10. Risks and Mitigations

- **Over-scoping:** build the core loop first and cut features that do not support it.
- **Optimistic accuracy on synthetic data:** add noise and variety, and say so in the README.
- **LLM arithmetic errors:** all totals and dates are computed in code.
- **Cost and rate limits:** pre-filter, batch, cache by `(content_hash, prompt_version, model)`.
- **Privacy (if Gmail is added):** redact before LLM calls, store extracted fields only, use testing mode.

## 11. Definition of Done

- One command starts the whole stack locally.
- The eval report is in the README with precision and recall numbers.
- The dashboard and chatbot work on the demo dataset.
- A live deployed demo link exists.
- The architecture diagram and a short design write-up are published.

## 12. Resume Bullets (draft)

- Built Reccur, an agentic subscription tracker using LangGraph, Gemini and Pydantic that extracts billing data from emails with X% field accuracy on a labelled evaluation set.
- Designed a multi-step workflow with validation, retry, human-in-the-loop review and idempotent persistence into PostgreSQL.
- Delivered a FastAPI backend and Streamlit dashboard with a tool-calling chatbot, containerised and deployed on GCP (Cloud Run and Neon Postgres).

## 13. Immediate Next Steps

1. Finish Phase 0 checkpoint (Docker when needed, pre-commit install, push CI).
2. Phase 1: define the Pydantic extraction model and enums.
3. Phase 2: define the synthetic email schema, ground-truth format, and `FileEmailSource`, then generate the first 50 emails.
