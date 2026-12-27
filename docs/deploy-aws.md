# Deploying Reccur to AWS

Reccur ships as a **single container** (FastAPI API + static `/ui/` dashboard + automatic Alembic migrations on startup). No separate frontend server or Node.js build step is needed.

> **Note:** AWS App Runner entered maintenance mode and stopped accepting new customers on April 30, 2026. Use **Amazon ECS Express Mode** (AWS's direct replacement) or **EC2 + Docker Compose** below.

---

## Option A (Managed / AWS-Recommended): Amazon ECR + ECS Express Mode + Neon Postgres

AWS's streamlined replacement for App Runner — provisions an ECS Fargate service, Application Load Balancer (shared across up to 25 services), HTTPS `*.on.aws` domain, auto-scaling, and CloudWatch Logs automatically from your container image.

- **Compute:** Amazon ECS Express Mode (AWS Fargate)
- **Database:** [Neon](https://neon.tech) free-tier Postgres (or Amazon RDS for PostgreSQL `db.t4g.micro`)
- **Secrets:** AWS Secrets Manager / SSM Parameter Store (never commit `.env` or API keys)
- **Cost note:** Express Mode has no feature fee, but you pay for the underlying **Fargate compute + Application Load Balancer** (~$16–20/mo base for an ALB even when idle). For a lower-cost demo, see **Option B** or **Option C**.

### 1. Create a database
Create a free-tier PostgreSQL 16 project on **Neon** (or an RDS PostgreSQL 16 instance) and copy the connection string.

> `reccur.db.session.normalize_database_url()` automatically converts `postgres://` and `postgresql://` URLs to `postgresql+psycopg://`, so Neon/RDS URLs work directly (keep `?sslmode=require`).

### 2. Build & push the image to Amazon ECR
Prerequisites: [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) configured (`aws configure`), Docker Desktop running.

```powershell
# Replace with your AWS account ID and preferred region
$ACCOUNT_ID = "<YOUR_AWS_ACCOUNT_ID>"
$REGION = "ap-south-1"
$REPO = "reccur"
$REGISTRY = "$ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com"

# Create the ECR repository (first time only)
aws ecr create-repository --repository-name $REPO --region $REGION

# Log Docker in to ECR
aws ecr get-login-password --region $REGION | docker login --username AWS --password-stdin $REGISTRY

# Build and push (Fargate defaults to linux/amd64)
docker build --platform linux/amd64 -t "${REGISTRY}/${REPO}:latest" .
docker push "${REGISTRY}/${REPO}:latest"
```

### 3. Deploy with Amazon ECS Express Mode
In **AWS Console → Amazon ECS → Express Mode (or Create Express Gateway Service)**:
1. **Container image:** select `<ACCOUNT_ID>.dkr.ecr.<REGION>.amazonaws.com/reccur:latest`.
2. **Roles:** let the console create (or select) the standard **task execution role** and **infrastructure role**.
3. **Networking / Port:**
   - **Container port:** `8000`
   - **Health check path:** `/health` *(also defined via `HEALTHCHECK` in `Dockerfile`)*
4. **Compute:** `0.25 vCPU / 0.5 GB` (or `0.5 vCPU / 1 GB`) to minimize Fargate cost.
5. **Environment variables / Secrets** (prefer **Secrets Manager** references for secrets):

| Variable | Value |
| --- | --- |
| `DATABASE_URL` | `postgresql://...?sslmode=require` *(secret)* |
| `GOOGLE_API_KEY` | `<your Gemini key>` *(secret)* |
| `GEMINI_MODEL` | `gemini-2.5-flash` |
| `RUN_MIGRATIONS` | `true` |
| `MAX_EMAILS_PER_SCAN` | `30` |
| `RATE_LIMIT_CHAT_PER_MIN` | `10` |
| `RATE_LIMIT_SCAN_PER_MIN` | `3` |
| `MAX_DAILY_LIVE_LLM_CALLS` | `100` |
| `LANGSMITH_TRACING` | `false` *(or `true` + `LANGSMITH_API_KEY`)* |

6. Deploy — ECS starts the container, runs `alembic upgrade head` automatically, verifies `/health`, and gives you a public HTTPS `*.on.aws` URL that redirects `/` → `/ui/`.

---

## Option B (Lowest Cost / Single VM): AWS EC2 + Docker Compose

Best if you want a **Free Tier / minimal-cost** AWS deployment without ALB charges:

1. Launch an Ubuntu 24.04 EC2 instance (`t2.micro` or `t3.micro`; security group allowing TCP `22` from your IP only, plus `80`/`443` or temporary `8000`).
2. Install Docker + Compose plugin on the instance.
3. Clone this repo and create `.env` on the server (with `GOOGLE_API_KEY` and a strong `POSTGRES_PASSWORD`).
4. Start both Postgres and Reccur:
   ```bash
   docker compose --profile app up -d --build
   ```
5. Put Caddy or nginx in front of `127.0.0.1:8000` for HTTPS if exposing publicly.

---

## Option C (Flat Low Bill): Amazon Lightsail Container Service

If you want managed HTTPS containers with a **predictable flat monthly bill** (starting around `$7/mo` nano tier) and no ALB/IAM setup:
1. Create a Lightsail Container Service (`nano` or `micro`) and pair it with free-tier Neon Postgres.
2. Push `reccur:local` using `aws lightsail push-container-image`.
3. Create a deployment exposing port `8000`, health check `/health`, and the same env vars table above.

---

## Demo Data & Free-Tier Safety

- `data/train/` and `data/test/` are included in the Docker image.
- `data/cache/` is intentionally excluded from Git and Docker builds by default so local caches aren't baked into public images. On a fresh cloud deploy, enabling **Allow live AI analysis** (capped by `MAX_DAILY_LIVE_LLM_CALLS` and rate limits) works out of the box with `GOOGLE_API_KEY`.
- If you want a **0-LLM-call** public demo container, mount your pre-generated `extractions.json` at `/app/data/cache/extractions.json` (read-only volume or fetch from private S3 on startup).

## Cost & Teardown Checklist

- Set an **AWS Billing Budget** alert (e.g., `$5/mo`) before deploying.
- Delete the **ECS Express Mode service + ALB**, **ECR images**, **EC2 instance**, or **RDS instance** (if used) after your demo window to avoid ongoing charges.
