# Reccur: Implementation Plan by Phase

Dec 19, 2026 · @Prince Chauhan

The build is split into 14 small phases, each ending in a checkpoint you can verify yourself.

## Phase checklist

Mark each phase complete here (and update its row in the table below) once its checkpoint passes.

- [x] Phase 0: Project setup
- [x] Phase 1: Pydantic schemas
- [x] Phase 2: Synthetic data and email source *(template-based; Gemini paraphrasing optional once API key is set)*
- [x] Phase 3: Database layer
- [x] Phase 4: Cleaning emails
- [x] Phase 5: First Gemini extraction
- [x] Phase 6: LangGraph pipeline
- [x] Phase 7: Dedupe and merge
- [x] Phase 8: Evaluation *(frozen `data/test` pipeline + regex done; full 81-email `zero_shot` optional)*
- [x] Phase 9: FastAPI backend
- [x] Phase 10: Review loop
- [x] Phase 11: Chat agent
- [x] Phase 12: Streamlit dashboard
- [ ] Phase 13: Ship it *(LangSmith tracing + guardrails done; Dockerfiles/deploy/demo pending)*
- [ ] Phase 14: Optional: real Gmail

## Phase overview

| Phase | Focus | What you'll learn | Plan week | Status |
| --- | --- | --- | --- | --- |
| 0 | Project setup | Project layout, Docker Compose, pytest, CI | 1 | Done |
| 1 | Pydantic schemas | Validation, enums, conditional validators, money as Decimal | 1 | Done |
| 2 | Synthetic data and email source | LLM data generation, labels, train and test splits, the EmailSource interface | 1 | Done (Gemini paraphrase hook optional) |
| 3 | Database layer | SQLAlchemy, Alembic, constraints, upserts, CI with Postgres | 1 | Done |
| 4 | Cleaning emails | Normalization, redaction, pre-filter rules | 2 | Done |
| 5 | First Gemini extraction | Structured output, prompt iteration, response caching | 2 | Done |
| 6 | LangGraph pipeline | State, nodes, conditional edges, retries, checkpointer | 2 | Done |
| 7 | Dedupe and merge | Idempotency, matching keys, price history | 3 | Done |
| 8 | Evaluation | Precision and recall, baselines, cost and latency, one frozen test run | 3 | Done (full `zero_shot` test optional) |
| 9 | FastAPI backend | Routers, dependencies, response models, API tests | 4 | Done |
| 10 | Review loop | Human-in-the-loop, re-entering a graph, transactions | 4 | Done |
| 11 | Chat agent | Tool calling, grounding answers in SQL, a chat endpoint | 4 | Done |
| 12 | Streamlit dashboard | App state, charts, calling an API | 4 | Done |
| 13 | Ship it | Tracing, guardrails, containers, cloud deploy, README | 5 | In progress (tracing + guardrails done) |
| 14 | Optional: real Gmail | OAuth 2.0, incremental sync | later | Pending |

## Phase 0: Project setup

Goal: a clean repo where tests run and Postgres starts with one command.

- [x] Create the repo and initialise it with `uv init` (`reccur`).
- [x] Lay out folders: `src/reccur`, `tests`, `data`, `scripts`.
- [x] Write a `docker-compose.yml` with `postgres:16` (connect with `psql` once Docker Desktop is installed, or use Neon in Phase 3).
- [x] Add ruff, pytest and pre-commit, then write one passing test.
- [x] Add a CI workflow that runs lint and tests on push.
- [x] Run `uv run pre-commit install`, commit, and push to verify CI is green.
- [x] Start Postgres (`docker compose up -d`) and connect with `psql` (can defer until Phase 3).

**Checkpoint:** `docker compose up` starts Postgres, `pytest` passes, and CI is green.

Think about: why pin the Postgres major version instead of using `latest`?

## Phase 1: Pydantic schemas

Goal: define the contract between the LLM and the rest of your code.

- [x] Create enums: `EmailType`, `Frequency`, `EventType`.
- [x] Create `ExtractedItem`: `merchant`, `plan_name`, `account_hint`, `amount` (optional), `currency`, `frequency`, `event_date`, `next_renewal_date`, `confidence`.
- [x] Create `ExtractionResult`: email type plus a list of items, so multi-item receipts can be flagged.
- [x] Make validation depend on `EmailType`: promo and other emails carry no items, and cancellation and trial-ending items may have no amount because no charge happened.
- [x] Whenever an amount is present, require it to be greater than zero. Also require an ISO currency code and a confidence between 0 and 1.
- [x] Write tests for valid and invalid examples, including emails with no items and items with no amount.

**Checkpoint:** at least 10 unit tests pass, and invalid inputs raise `ValidationError`.

Think about: why `Decimal` for money and not `float`?

## Phase 2: Synthetic data and ground truth

Goal: a labelled dataset you trust, with a test split you never touch while tuning.

- [x] Write email templates for about 10 merchants, including Indian ones (Hotstar, Jio, UPI autopay).
- [ ] Use Gemini to produce varied wording, formatting and HTML clutter. *(varied wording, forwarding, and HTML clutter generated from templates; `--use-gemini` hook ready once `GEMINI_API_KEY` is set in Phase 5)*
- [x] Define a ground-truth JSONL format: email id, email type, expected items.
- [x] Generate train and test splits separately, with different templates and seeds.
- [x] Add hard negatives: unrelated bank alerts, one-time orders, promos, newsletters.
- [x] Read 20 emails by hand to catch bad labels.
- [x] Define an `EmailSource` protocol and a `FileEmailSource` that reads a split from disk. Everything later reads emails through it, and Phase 14 adds Gmail behind the same interface.

**Checkpoint:** `data/train` and `data/test` exist with label counts per email type, `FileEmailSource` reads both, and the test split is frozen.

Think about: what could make synthetic data too easy, and how would you notice?

## Phase 3: Database layer

Goal: the five tables exist, and the constraints enforce your dedupe rules.

- [x] Write SQLAlchemy models for `subscriptions`, `payments`, `subscription_events`, `processed_emails` and `review_queue`.
- [x] Create the first Alembic migration and test upgrade and downgrade.
- [x] Add `UNIQUE NULLS NOT DISTINCT` on `(merchant, currency, plan_name, account_hint)`.
- [x] Make payments idempotent on `(source_email_id, item_index)`, not on the email id alone, so a multi-item receipt can store several payments without a schema change.
- [x] Write small repository functions for insert and upsert.
- [x] Test that inserting the same subscription twice yields one row, including when plan and account hint are empty, and that the same `(source_email_id, item_index)` twice yields one payment.
- [x] Add a `services: postgres:16` container to the CI workflow so the database tests run in CI.

**Checkpoint:** migrations run up and down, and the constraint tests pass.

Think about: what would break if the unique key were a plain `UNIQUE` with NULL columns?

## Phase 4: Cleaning emails

Goal: deterministic code that prepares emails before any LLM call, so later failures are never caused by HTML noise or sensitive data.

- [x] Write `normalize`: strip HTML, truncate long threads, compute a content hash.
- [x] Write `redact`: mask card numbers, account numbers and long digit strings.
- [x] Write pre-filter rules on sender and keywords.
- [x] Write tests first, from real-looking examples in your dataset.
- [x] Measure how many negatives the filter drops and whether any positives are lost.

**Checkpoint:** unit tests pass, and the pre-filter keeps 100% of training positives.

Think about: what is the cost of a false negative here compared with a false positive?

## Phase 5: First Gemini extraction

Goal: one plain function that turns a cleaned email into an `ExtractionResult`, with no LangGraph yet.

- [x] Get a Gemini API key and install the SDK.
- [x] Write `extract(email_text) -> ExtractionResult` using structured output with your Pydantic schema.
- [x] Keep the prompt in a versioned constant, `PROMPT_VERSION`.
- [x] Add a local response cache keyed on `(content_hash, prompt_version, model)`, so reruns cost nothing and prompt edits never serve stale answers.
- [x] Run it on 20 cleaned training emails and print the results.
- [x] Study the failures, change the prompt, and compare version 1 against version 2 by eye.

**Checkpoint:** you can explain every failure in your 20-email sample, and rerunning an unchanged prompt makes zero API calls.

Think about: which failures are prompt problems and which are schema problems?

## Phase 6: LangGraph pipeline

Goal: wrap Phases 4 and 5 in a graph with branching and retries.

- [x] First build a toy two-node graph to learn state, nodes and edges.
- [x] Define the pipeline state: email, normalized text, extraction, errors, retry count.
- [x] Add nodes: normalize and redact, pre-filter, classify and extract, validate.
- [x] Add a conditional edge so non-subscription emails exit early.
- [x] Add a validate-and-retry loop with a retry counter, then route failures to the review queue.
- [x] Add a checkpointer and run the graph over the training set.

**Checkpoint:** the graph diagram prints, 100 emails run end to end, and you can trace one email that retried.

Think about: which decisions belong in graph edges and which inside a node?

## Phase 7: Dedupe, merge and persist

Goal: repeated and related emails collapse into the right records.

- [x] Write merchant name normalization.
- [x] Match subscriptions on `(merchant, currency, plan_name, account_hint)`, never on amount.
- [x] On an amount change, update the subscription and write a `price_change` event.
- [x] Add charge-level dedupe for a receipt and a bank alert within 2 days.
- [x] Make persistence idempotent using `email_id` and `content_hash`.
- [x] Test that a refund nets against the charge and does **not** overwrite `last_charge_date`.

**Checkpoint:** running the pipeline twice changes nothing, a price hike creates one subscription and one event, and a refund preserves `last_charge_date`.

Think about: what happens when the same email arrives twice with different ids?

## Phase 8: Evaluation

Goal: numbers that prove the pipeline works and show where it fails.

- [x] Write a script that reads labelled emails through `FileEmailSource`, runs the pipeline and compares the output.
- [x] Compute detection precision and recall, field-level accuracy and subscription-level accuracy.
- [x] Record cost per email, latency per email and the retry recovery rate (how many validation failures the retry fixes).
- [x] Build two baselines: a regex extractor and Gemini zero-shot without validation (using its own `prompt_version`, e.g. `baseline_zero_shot_v1`, so it never collides in the cache).
- [x] Break errors down by email type.
- [x] Tune prompts on the training split only.
- [x] When tuning is finished, run the frozen test split once and write training and test results to a markdown report. *(pipeline + regex complete in `docs/eval-report.md`; full 81-email `zero_shot` held back to preserve free-tier quota)*

**Checkpoint:** the report exists with training and test results, and the pipeline beats both baselines on the test split. Do not tune after seeing the test results.

Think about: which metric would an interviewer challenge first, and why?

## Phase 9: FastAPI backend

Goal: expose the pipeline and the data over HTTP.

- [x] Create the app, a database session dependency and response models.
- [x] Build endpoints: run a scan, list subscriptions, list upcoming payments, get the spend summary.
- [x] Return totals grouped per currency.
- [x] Write API tests with `TestClient`.

**Checkpoint:** the Swagger page lists every endpoint, and the API tests pass.

Think about: where should the business logic live, in the endpoint or below it?

## Phase 10: Review loop

Goal: low-confidence and multi-item emails can be fixed by a human and reprocessed.

- [x] Add endpoints to list, approve, edit and drop review items.
- [x] Re-enter the graph at the validate node with corrected fields.
- [x] Accept a list of items for a multi-item receipt.
- [x] Insert the kept items and mark the row resolved inside a single database transaction.
- [x] Return `409 Conflict` if the row is already resolved.

**Checkpoint:** a three-item receipt is resolved with two items kept and one dropped, the data is correct, and a second submit returns `409 Conflict`.

Think about: how do you stop a double-click from creating duplicate records?

## Phase 11: Chat agent

Goal: natural-language questions answered only from your data.

- [x] Write the tools as plain Python functions over SQL: active subscriptions, upcoming payments, totals per currency, stale subscriptions, review candidates, subscription details.
- [x] Start with LangGraph's prebuilt tool-calling agent, then rebuild it as a custom graph to see what it does. *(implemented directly as a custom `agent <-> tools` `StateGraph` using `google-genai` function declarations with zero extra LangChain bloat)*
- [x] Write a system prompt that forbids answers not backed by tool results.
- [x] Expose the agent through a `POST /chat` endpoint in FastAPI.
- [x] Test 10 questions against expected tool calls and expected numbers.

**Checkpoint:** answers match direct SQL results, and the agent says so when there is no data.

Think about: how would you detect the agent inventing a number?

## Phase 12: Dashboard

Goal: a demo-ready UI over the API.

- [x] Build tabs: subscriptions, upcoming payments, spend, review queue, chat.
- [x] Draw spend charts per currency.
- [x] Wire the review tab to the resolve endpoints.
- [x] Wire the chat tab to `POST /chat` over HTTP, never by importing the agent directly.
- [x] Add a button that loads the demo dataset into a fresh database.
- [x] Replaced initial Streamlit UI with a zero-dependency HTML/CSS/JS web dashboard served straight by FastAPI at `/ui/` (interactive SVG donut charts, deterministic insights + cached AI brief, collapsible hamburger drawer).

**Checkpoint:** you can demo the full flow from an empty database in under 3 minutes.

Think about: what does Streamlit re-run on every click, and how does that affect your design?

## Phase 13: Ship it

Goal: a public demo, a tracing view and a README that sells the project.

- [x] Add LangSmith tracing.
- [x] Add guardrails before sharing the URL: a maximum number of emails per scan, a per-minute rate limit on `/chat` and `/scan`, and a Gemini API budget cap or alert. *(plus code-level off-topic chat refusal when zero SQL tools are called)*
- [x] Write a `Dockerfile` for the FastAPI server + static `/ui/` web dashboard.
- [x] Deploy to AWS (ECR + ECS Express Mode + Neon Postgres) — guide in [deploy-aws.md](deploy-aws.md); secrets kept out of the repo.
- [x] Publish the verified Phase 8 test results, and re-run the test split only if the pipeline has changed.
- [x] Record a demo GIF and screenshots.
- [x] Write the README: architecture diagram, eval table, limitations, how to run locally.

**Checkpoint:** a public URL works with demo data, the guardrails are on, and the README is complete.

Think about: what limitation would you rather state yourself than have an interviewer find?

## Phase 14: Optional real Gmail

Goal: connect your own mailbox without changing the pipeline.

- [ ] Implement `GmailEmailSource` behind the existing interface.
- [ ] Use OAuth 2.0 with `gmail.readonly`, in testing mode, with your own account only.
- [ ] Redact before any LLM call and store only extracted fields.
- [ ] Add incremental sync using `historyId` and a scheduled scan.

**Checkpoint:** your own mailbox scans end to end, and the synthetic demo still works.

Think about: what would change if this were a public app with other users' mailboxes?
