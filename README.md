# MediPay Agent

**An evidence-grounded GraphRAG AI assistant for Vietnam Social Health Insurance (BHYT) regulations and hospital fee explanations with verifiable citations.**

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-Orchestration-1C3C3C)](https://www.langchain.com/langgraph)
[![Next.js](https://img.shields.io/badge/Next.js-16.3-000000?logo=nextdotjs&logoColor=white)](https://nextjs.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2F%20Supabase-336791?logo=postgresql&logoColor=white)](https://supabase.com/)
[![Qdrant](https://img.shields.io/badge/Qdrant-1.19-DC244C)](https://qdrant.tech/)
[![Neo4j](https://img.shields.io/badge/Neo4j-5.26-008CC1?logo=neo4j&logoColor=white)](https://neo4j.com/)
[![Redis](https://img.shields.io/badge/Redis-7.4%20%2F%20Upstash-DC382D?logo=redis&logoColor=white)](https://redis.io/)
[![Docker](https://img.shields.io/badge/Docker-Distroless-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)

[Key Features](#key-features) · [System Architecture](#system-architecture) · [Corpus & Active Release](#corpus--active-release) · [Tech Stack](#tech-stack) · [Local Setup](#local-setup--development) · [API Reference](#api-reference) · [Testing & Evaluation](#testing-quality--evaluation) · [Production & Ops](#production-deployment--operations) · [Documentation](#documentation)

---

**Live Production Endpoints:**
- **Web App (Vercel):** `https://medipay-ai.vercel.app`
- **Backend API (Render):** `https://medipay-api-1u5t.onrender.com` (Swagger UI: `/docs` · Health: `/health` · Readiness: `/ready`)

> **Core Principle:** *Every answer must be grounded strictly in verified legal evidence from the active dataset release — when supporting evidence is insufficient, the agent abstains (`NO_EVIDENCE_RESPONSE`) rather than fabricating articles, clauses, or reimbursement rates.*

---

## Key Features

- **Multi-Channel Hybrid GraphRAG (`Seed → Expand → Re-retrieve → Verify`):**
  Combines exact legal document-number/metadata lookup, PostgreSQL Full-Text Search (`tsvector`), semantic search (Qdrant HNSW with `text-embedding-3-small`, 1536 dimensions), title/operative recall, hierarchical **PageIndex** resolution (`Chapter → Article → Clause → Point`), and **Neo4j** graph expansion (`approved_evidence`). Neo4j is used strictly for relationship discovery; all text fed into the LLM is **re-retrieved and hydrated directly from PostgreSQL** with `input_sha256` provenance verification.
- **Legal Hierarchy Reranking & Jurisdiction Routing:**
  Ranks retrieved passages according to Vietnamese statutory authority (`Law > Decree > Consolidated Document > Circular > Local Regulations`) and applies two-tier jurisdiction routing: prioritizing national regulations for country-wide policy questions, while boosting Hanoi or explicitly named provincial regulations for local fee schedules and subsidy rules.
- **Guardrail & Public Citation Contract:**
  Strips 100% of internal identifiers (`EVIDENCE_ID`, `DOCUMENT_ID`, `CHUNK_ID`, `SHA-256`, hidden reasoning blocks) before responses leave the backend. The SSE endpoint `/api/v1/chat/stream` emits the `final` event only after evidence verification and guardrails complete, attaching public citations and official source links (`source_url`).
- **Fail-Open Redis L2 Cache & Distributed Protection:**
  Two-tier caching (**L1 in-memory** + **L2 Redis** via [redis_cache.py](src/integrations/redis_cache.py)) for query `embedding` vectors, release-scoped `RetrievalBundle` payloads, and `low-risk` answers (excluding `temporal`, `relational`, and evidence-verification intents). Pairs with Lua-backed `RedisRateLimiter` (sliding window) and `RedisCostQuota` (atomic counter) in [limits.py](src/api/limits.py), automatically falling back to `InMemoryRateLimiter` / `InMemoryCostQuota` if Redis is unavailable.
- **Resilience & Zero-Downtime Release Cutover:**
  Built-in `AsyncCircuitBreaker`, singleflight `asyncio.Lock` deduplication for concurrent embedding calls, streaming chunked-body size enforcement (`MAX_REQUEST_BODY_BYTES`), and atomic zero-downtime data cutovers via Qdrant alias `medical_legal_active` and PostgreSQL `ops.active_release`.
- **Web Application & Admin Review Queue:**
  Built with **Next.js 16 + React 19**, featuring a static landing page ([web/app/route.ts](web/app/route.ts) → [web/public/landing.html](web/public/landing.html)), step-by-step SSE chat progress (`started` → `retrieve_vectors` → `assemble_context` → `verify_evidence` → `generate` → `guardrail`), per-user conversation history (Firebase Auth / Google OAuth), and an Admin Review Queue (`/admin/review`) with audit trails.

---

## System Architecture

```mermaid
flowchart TB
    User["User / Reviewer"] --> Web["Next.js 16 Web UI<br/>(Landing · Chat SSE · Admin Review)"]
    Web --> API["FastAPI Backend (src/main.py)<br/>Request-ID · Body Guard · Rate Limit · Cost Quota · Auth"]

    API --> Agent["LangGraph Agent (src/agents/graph.py)<br/>intake → extract_entities → retrieve_vectors →<br/>assemble_context → verify_evidence → generate → guardrail"]
    Agent --> Runtime["GraphRagRuntime (src/services/chat.py)<br/>L1 RAM Cache · L2 Redis Cache · Circuit Breaker · Singleflight"]

    Runtime --> PG[("PostgreSQL / Supabase<br/>Canonical Corpus · FTS · PageIndex<br/>Conversations · Review Queue")]
    Runtime --> QD[("Qdrant Vector DB<br/>Alias: medical_legal_active<br/>1536d HNSW")]
    Runtime --> NEO[("Neo4j Knowledge Graph<br/>approved_evidence<br/>Amends · Supersedes · Guides")]
    Runtime --> RD[("Redis<br/>L2 Cache (Embedding / Bundle / Answer)<br/>Sliding-window Rate Limit & Cost Quota")]
    API -.-> RD

    Runtime --> LLM["LLM Provider<br/>Google Vertex AI (Gemini) / OpenAI-compatible"]
    Runtime --> EMB["Embedding Provider<br/>OpenRouter / OpenAI (text-embedding-3-small)"]
    API -.-> OBS["Observability<br/>Langfuse Tracing · Prometheus /metrics"]
```

### Data & Cache Stores

| Store | Primary Responsibility | Production Managed Service | Local Docker (`docker-compose.yml`) |
| :--- | :--- | :--- | :--- |
| **PostgreSQL** | Canonical source of truth: normalized legal documents, chunks, `legal_units` (PageIndex), `tsvector` full-text search, conversation history, and review queue | Supabase PostgreSQL | `postgres:16.4-alpine` (port `55432`) |
| **Qdrant** | Vector store for semantic recall served behind the `medical_legal_active` alias | Qdrant Cloud | `qdrant/qdrant:v1.19.0` (port `56333`) |
| **Neo4j** | Knowledge graph storing `approved_evidence` inter-document relations for graph expansion | Neo4j Aura | `neo4j:5.26-community` (ports `57474` / `57687`) |
| **Redis** | L2 cache (embeddings, retrieval bundles, low-risk answers) and distributed rate limit / cost quota with fail-open in-memory fallback | Upstash Redis (`rediss://`) | `redis:7.4-alpine` |

---

## Corpus & Active Release

Active serving release metrics recorded in [docs/SERVING_CORPUS.md](docs/SERVING_CORPUS.md):

| Metric | Current Value |
| :--- | :--- |
| **Dataset / Release ID** | `snapshot-5dfc6bb64d046a1c` |
| **Serving Corpus Directory** | `data/clean/serving_p151_hanoi/` |
| **Documents** | `318` documents (`314` `answer_ready`; ~65 national regulations + provincial documents including the Hanoi module) |
| **PostgreSQL Chunks** | `~11,546` chunks |
| **Qdrant Vectors** | `~10,112` vectors (`text-embedding-3-small`, `1536` dims, alias `medical_legal_active`) |
| **Neo4j Graph** | `318` nodes / `173` relationships |

### Offline Release Pipeline

```text
CSV corpus (data/clean/serving_*)
   → build canonical snapshot
   → embed_snapshot (generate passage embeddings)
   → ingest PostgreSQL (canonical documents, chunks, PageIndex, tsvector)
   → qdrant_release --activate (upload vectors & switch medical_legal_active alias)
   → import Neo4j (nodes & edges scoped to dataset_id)
   → align_release_registry (mark all 3 projections ready & activate ops.active_release)
```

---

## Tech Stack

| Layer | Technologies & Libraries |
| :--- | :--- |
| **Backend API** | Python 3.11+, FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2 (Async) + `asyncpg` |
| **AI & GraphRAG** | LangGraph, LangChain, Google GenAI / Vertex AI (`gemini-3.1-flash-lite`), OpenRouter / OpenAI Embeddings (`text-embedding-3-small`), `tiktoken` |
| **Database & Cache** | PostgreSQL 16 (Supabase), Qdrant `1.19.0`, Neo4j `5.26`, Redis `7.4` (`redis.asyncio`, `redis==5.3.1`) |
| **Frontend Web** | Next.js `16.3.2` (App Router), React `19.2`, TypeScript `5.7`, Firebase Web SDK `11.6`, GSAP `3.15` |
| **Auth & Observability** | Firebase Admin SDK, Google OAuth2 ID Token verification, Langfuse Tracing, Prometheus `/metrics` |
| **DevOps, Quality & Eval** | Docker (multi-stage `python:3.11-slim-bookworm` → `distroless/python3-debian12:nonroot`), Docker Compose, Render, Vercel, `uv`, `pytest`, `Ruff`, `ESLint`, `RAGAS 0.3.9` |

---

## Project Structure

```text
.
├── src/                        # FastAPI backend, LangGraph & GraphRAG runtime
│   ├── agents/                 # LangGraph state graph, nodes & system prompts
│   ├── api/                    # Routes (/chat, /chat/stream, /auth, /admin/reviews), rate limits, public contract
│   ├── application/            # Application use-cases & LangGraph adapters
│   ├── db/                     # SQLAlchemy models, async session, GraphRepository
│   ├── domain/                 # Domain ports & claim verification models
│   ├── graph_rag/              # Chunking, extraction, ingestion & retrieval primitives
│   ├── integrations/           # Embeddings, Qdrant, Neo4j, Redis L2 cache, Langfuse
│   ├── models/                 # Pydantic schemas & graph models
│   ├── services/               # Chat runtime, circuit breaker, conversations, query rewrite, metrics
│   ├── config.py               # Settings & production contract validation
│   ├── main.py                 # FastAPI entrypoint, middleware, /health, /ready, /metrics
│   └── runtime_entrypoint.py   # Container entrypoint
├── web/                        # Next.js 16 Frontend (App Router)
│   ├── app/                    # route.ts (landing), /chat, /login, /admin/review
│   ├── components/             # Auth guard, OAuth bridge, Admin review UI components
│   ├── lib/                    # API client (SSE stream), AuthContext, Firebase client
│   └── public/                 # landing.html, brand assets & BHYT card mockups
├── database/                   # DB management, schema, offline pipeline & cutover tooling
│   ├── postgres/               # Forward/rollback SQL migrations & runner (sole DDL authority)
│   ├── qdrant/                 # Qdrant projection contract & release notes
│   ├── neo4j/                  # Graph importer & tests
│   ├── pipeline/               # Offline canonicalization, indexing & ingest
│   ├── corpus/                 # Corpus builders, parity checks, backup/restore & ablation tools
│   ├── audit/                  # Read-only corpus audit tooling
│   └── firebase/               # Client-side Firebase auth helpers
├── packages/corpus_pipeline/   # Reusable canonicalization, PageIndex, table & retrieval helpers
├── eval/                       # Evaluation harness (golden_eval, bhyt_eval, custom_bhxh_eval) & reports
├── tests/                      # Unit, API, agent, DB, integration, answer-quality & red-team tests
├── scripts/                    # Env/deploy/platform contract checks, Redis & Qdrant smoke checks, drills
├── ops/                        # Operational runbooks (deploy, observability, restore, secret rotation) & alerts
├── requirements/               # Split lockfiles: runtime, dev, migrate, pipeline (.in / .lock)
├── docs/                       # Presentation guides, serving corpus stats, Qdrant & Redis setup
├── data/                       # Legal corpus & benchmark datasets (clean/, eval/)
├── presentation/               # Pitch deck & demo materials
├── docker-compose.yml          # Full local stack (Postgres, Qdrant, Neo4j, Redis, Migrate, API, Web)
├── Dockerfile                  # Production multi-stage Distroless image for Backend API
├── render.yaml                 # Render Blueprint for medipay-api
└── Makefile                    # Standardized dev, check, build & deploy-contract commands
```

---

## Local Setup & Development

### Prerequisites

- **Python `3.11+`** and **`uv`** (recommended) or `pip`
- **Node.js `20+`** and `npm`
- **Docker & Docker Compose** (required when running the full containerized `local-full` stack)

### Option 1: Full-Stack via Docker Compose (`local-full`)

Starts **PostgreSQL + Qdrant + Neo4j + Redis + Migration job + Backend API + Frontend Web**:

1. Create `.env` from the template:
   ```bash
   cp .env.example .env
   ```
   *(Populate your LLM/embedding keys such as `OPENAI_API_KEY` or Google Vertex AI & Firebase configuration in `.env`.)*

2. Launch the full stack:
   ```bash
   make dev
   # Or directly:
   docker compose --profile local-full up -d --build
   ```

3. Verify the running services:
   - Web UI: `http://localhost:3000`
   - Backend API: `http://localhost:8000` (Swagger UI: `http://localhost:8000/docs`)
   - Health & Readiness: `make health` (or `GET /health` and `GET /ready`)
   - Stop services: `make down`

### Option 2: Native Local Development (Dev Mode)

<details>
<summary><strong>Windows (PowerShell)</strong></summary>

1. Create a Python 3.11 virtual environment and install locked dependencies:
   ```powershell
   uv venv --python 3.11 .venv
   uv pip install --python .\.venv\Scripts\python.exe --require-hashes -r requirements\dev.lock
   npm --prefix web ci
   ```

2. Copy environment templates:
   ```powershell
   Copy-Item .env.example .env
   Copy-Item web\.env.example web\.env.local
   ```
   Fill in your database, LLM/embedding, and Firebase settings in `.env` and `web\.env.local`.

3. Validate the environment contract and start Backend + Frontend:
   ```powershell
   .\.venv\Scripts\python.exe scripts\check_env_contract.py --env-file .env --mode local

   # Terminal 1 — Backend API
   .\.venv\Scripts\python.exe -m uvicorn src.main:app --host 0.0.0.0 --port 8000 --reload

   # Terminal 2 — Frontend Web
   npm --prefix web run dev
   ```

</details>

<details>
<summary><strong>Linux / macOS (Makefile)</strong></summary>

```bash
cp .env.example .env
cp web/.env.example web/.env.local

# Install locked Python (.venv from requirements/dev.lock) + Node dependencies & validate .env
make setup

# Terminal 1 — Backend API
uv run uvicorn src.main:app --host 0.0.0.0 --port 8000 --reload

# Terminal 2 — Frontend Web
npm --prefix web run dev
```

</details>

### Key Environment Variables

See [.env.example](.env.example) and [web/.env.example](web/.env.example) for the complete reference.

| Group | Key Variables | Notes |
| :--- | :--- | :--- |
| **App & Guard** | `APP_ENV`, `CORS_ORIGINS`, `MAX_REQUEST_BODY_BYTES`, `ALLOW_GUEST_ACCESS` | `production` enforces strict startup validation (DBs, auth, explicit CORS, `METRICS_TOKEN`). |
| **PostgreSQL** | `RUNTIME_DATABASE_URL`, `DATABASE_URL`, `MIGRATION_DATABASE_URL` | API runtime uses `RUNTIME_DATABASE_URL`/`DATABASE_URL`; DDL runs exclusively via `MIGRATION_DATABASE_URL`. |
| **Qdrant & Neo4j** | `QDRANT_URL`, `QDRANT_API_KEY`, `QDRANT_COLLECTION`, `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD` | Default Qdrant alias is `medical_legal_active`. See [docs/QDRANT_SETUP.md](docs/QDRANT_SETUP.md). |
| **Redis (Optional)** | `REDIS_URL`, `RATE_LIMIT_REDIS_URL`, `REDIS_CACHE_TTL_SECONDS`, `REDIS_SOCKET_TIMEOUT_SECONDS` | `effective_redis_url` prefers `REDIS_URL` and falls back to `RATE_LIMIT_REDIS_URL`. When unset or unreachable, the backend fails open to in-memory cache/limiters. See [docs/REDIS_SETUP.md](docs/REDIS_SETUP.md). |
| **LLM & Embedding** | `LLM_PROVIDER`, `MODEL_NAME`, `GOOGLE_PROJECT_ID`, `GOOGLE_LOCATION`, `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `EMBEDDING_API_KEY`, `EMBEDDING_MODEL` | Production defaults to Google Vertex AI (`gemini-3.1-flash-lite`) and OpenRouter (`openai/text-embedding-3-small`, 1536 dims). |
| **Auth & Monitoring** | `FIREBASE_SERVICE_ACCOUNT_JSON`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `METRICS_TOKEN` | Never expose `FIREBASE_SERVICE_ACCOUNT_JSON` or backend secrets in `web/`. |
| **Frontend (`web/`)** | `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_FIREBASE_*` | Public browser-safe configuration only. |

---

## API Reference

Interactive OpenAPI documentation is served at `/docs` when the backend is running.

### System & Health

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/` | Basic service metadata and links to `/docs`, `/health`, `/ready` |
| `GET` | `/health` | Liveness probe returning process status and `APP_ENV` |
| `GET` | `/ready` | Readiness probe checking `llm`, `embedding`, `database`, `qdrant`, and `neo4j` (returns `503` if degraded) |
| `GET` | `/metrics` | Prometheus metrics endpoint (requires `Authorization: Bearer <METRICS_TOKEN>` in production) |

### Agent (GraphRAG)

| Method | Endpoint | Auth | Description |
| :--- | :--- | :---: | :--- |
| `POST` | `/api/v1/chat` | Firebase Token or API Key | Synchronous grounded answer with sanitized public `citations` |
| `POST` | `/api/v1/chat/stream` | Firebase Token or API Key | Streams progress via Server-Sent Events (`status` → `final` → `done`) |
| `POST` | `/api/v1/analyze` | Firebase Token | Compatibility endpoint for single-turn legal analysis |
| `GET` | `/api/v1/status` | Public | Returns LangGraph GraphRAG agent availability |

### Auth, Conversations, API Keys & Admin Review Queue

| Method | Endpoint | Role | Description |
| :--- | :--- | :---: | :--- |
| `GET` | `/api/v1/auth/me` | User | Fetch the authenticated user's profile from `users` |
| `POST` | `/api/v1/auth/register` | User | Register or sync a user record from a Firebase ID token |
| `GET` | `/api/v1/auth/conversations` | User | List recent conversations owned by the authenticated user |
| `GET` | `/api/v1/auth/conversations/{conversation_id}/turns` | User | Retrieve turn history for a conversation |
| `DELETE` | `/api/v1/auth/conversations/{conversation_id}` | User | Delete an owned conversation |
| `POST` | `/api/v1/auth/api-keys` | User (Firebase) | Create a MediPay API key (returns full secret once) |
| `GET` | `/api/v1/auth/api-keys` | User (Firebase) | List the authenticated user's API keys (masked) |
| `DELETE` | `/api/v1/auth/api-keys/{key_id}` | User (Firebase) | Permanently revoke an owned API key |
| `GET` | `/api/v1/auth/admin/reviews` | Admin | List review queue items filtered by `status` and `domain` |
| `GET` | `/api/v1/auth/admin/reviews/{review_id}` | Admin | Fetch a review item along with its `review_audit_events` |
| `PATCH` | `/api/v1/auth/admin/reviews/{review_id}` | Admin | Accept or reject a review item and record an audit event |

### Using API Keys (Dùng API key)

Authenticated users with a verified email can create MediPay API keys (`mp_live_...`) in the **API** tab of `/chat`.

- **Allowed endpoints:** Only `POST /api/v1/chat` and `POST /api/v1/chat/stream`. Requests using an API key to `/api/v1/analyze` or `/api/v1/auth/*` are rejected with `403 api_key_not_allowed`, and API key chat calls do not write to web conversation history.
- **Account-level limits:** Rate limits (`20 req/min` default) and daily cost quotas (`30,000 units/day` default) are pooled across all keys belonging to the same user account.
- **Security (SEC-8 & SEC-12):** Never embed API keys in public frontend code or mobile apps — CORS only allows whitelisted web origins, so call the API from your backend/server scripts. API keys do not expire by default; rotate keys periodically and revoke unused keys immediately.

```bash
# Call /api/v1/chat with a MediPay API key
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <MEDIPAY_API_KEY>" \
  -d '{
    "message": "Mức hưởng BHYT khi khám chữa bệnh trái tuyến tại bệnh viện tuyến tỉnh được quy định như thế nào?"
  }'
```

```python
import os
import httpx

resp = httpx.post(
    "http://localhost:8000/api/v1/chat",
    headers={"Authorization": f"Bearer {os.environ['MEDIPAY_API_KEY']}"},
    json={"message": "Quyền lợi BHYT 5 năm liên tục được tính như thế nào?"},
    timeout=60.0,
)
resp.raise_for_status()
print(resp.json())
```

For streaming progress events (`status` → `final` → `done`), send the same request body and `Authorization` header to `POST /api/v1/chat/stream`.

### Quick API Example

```bash
# Check API health and dependency readiness
curl -s http://localhost:8000/health
curl -s http://localhost:8000/ready

# Query the BHYT GraphRAG agent (corpus queries are in Vietnamese)
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <FIREBASE_OR_GOOGLE_ID_TOKEN>" \
  -d '{
    "message": "Mức hưởng BHYT khi khám chữa bệnh trái tuyến tại bệnh viện tuyến tỉnh được quy định như thế nào?"
  }'
```

The SSE stream from `POST /api/v1/chat/stream` follows a strict verified lifecycle:
`event: status` (`started` → `retrieve_vectors` → `assemble_context` → `verify_evidence` → `generate` → `guardrail`) → `event: final` *(emitted only after guardrails pass)* → `event: done`.

---

## Testing, Quality & Evaluation

### 1. Quality Gates & Unit / Integration Tests

Run the full repository quality gate (environment contract, Ruff lint, ESLint, Next.js typegen/typecheck, pytest across `tests/`, `database/*/tests`, `eval/test_*.py`, and bytecode compilation):

```bash
make check
```

Or run targeted tests and connectivity smoke checks directly:

```bash
# Redis L2 cache, fail-open rate-limit fallback, and Chat Runtime tests
pytest tests/test_integrations/test_redis.py tests/test_services/test_limits.py tests/test_services/test_chat.py -v

# Live connectivity smoke checks (reads credentials from .env)
python scripts/verify_redis_connection.py
python scripts/verify_qdrant_connection.py
```

### 2. GraphRAG Evaluation (RAGAS Harness)

The evaluation suite in [eval/](eval/README.md) runs in an isolated `.eval-ragas-venv` environment (`ragas==0.3.9`) so runtime dependencies remain untouched. Live evaluation executes read-only against the active corpus with a **`0.60`** pass threshold across *faithfulness, response relevancy, context precision, context recall, factual correctness*, and deterministic behavioral gates:

```powershell
# Create isolated RAGAS venv (one-time setup)
python -m venv .eval-ragas-venv
.\.eval-ragas-venv\Scripts\python.exe -m pip install "ragas==0.3.9" "langchain-openai<1"

# Run read-only live evaluation on the golden dataset
.\.venv\Scripts\python.exe eval\golden_eval.py live `
  --source-dir data\raw `
  --out eval\results\canonical-live-ragas `
  --count 30 `
  --ragas-python .eval-ragas-venv\Scripts\python.exe `
  --evaluator-model gpt-4o-mini `
  --embedding-model text-embedding-3-small `
  --concurrency 3 `
  --threshold 0.60
```

---

## Production Deployment & Operations

- **Backend ([Dockerfile](Dockerfile), [render.yaml](render.yaml)):** Multi-stage build from `python:3.11-slim-bookworm` into `gcr.io/distroless/python3-debian12:nonroot`, running non-root with a read-only root filesystem (`read_only: true`) on Render.
- **Frontend ([web/vercel.json](web/vercel.json)):** Next.js App Router deployed on Vercel.
- **Pre-deploy contract verification:**
  ```bash
  make env-check-production
  make deploy-contract
  make render-validate
  ```
- **Monitoring & Alerting:** Prometheus metrics exposed at `/metrics` (protected by `METRICS_TOKEN`), alert rules defined in [ops/monitoring/prometheus-alerts.yml](ops/monitoring/prometheus-alerts.yml), and per-node LangGraph tracing via Langfuse.
- **Operational Runbooks:**
  - Deploy & Rollback: [ops/runbooks/deploy.md](ops/runbooks/deploy.md)
  - Observability & Metrics: [ops/runbooks/observability.md](ops/runbooks/observability.md)
  - Backup & Restore: [ops/runbooks/restore.md](ops/runbooks/restore.md)
  - Secret Rotation: [ops/runbooks/secret-rotation.md](ops/runbooks/secret-rotation.md)

---

## Documentation

| Document | Scope |
| :--- | :--- |
| [MEDIPAY_ARCHITECTURE_EASY.md](MEDIPAY_ARCHITECTURE_EASY.md) | 5-minute visual overview of the architecture (Vietnamese) |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Full technical architecture reference |
| [ARCHITECTURE_MEDIPAY_CURRENT.md](ARCHITECTURE_MEDIPAY_CURRENT.md) | Current system architecture specification |
| [SYSTEM_ARCHITECTURE_AND_STATUS.md](SYSTEM_ARCHITECTURE_AND_STATUS.md) | Cloud environment status and key engineering fixes |
| [docs/HUONG_DAN_THUYET_TRINH.md](docs/HUONG_DAN_THUYET_TRINH.md) | Team presentation & system walkthrough guide |
| [docs/SERVING_CORPUS.md](docs/SERVING_CORPUS.md) | Serving corpus metrics & provincial routing behavior |
| [docs/REDIS_SETUP.md](docs/REDIS_SETUP.md) | Upstash Redis, L2 cache & rate-limit setup guide |
| [docs/QDRANT_SETUP.md](docs/QDRANT_SETUP.md) | Qdrant Cloud & collection alias setup guide |
| [database/README.md](database/README.md) | Schema authority, migrations & release projection boundaries |
| [eval/README.md](eval/README.md) | RAGAS evaluation workflow & report interpretation |
| [GIT_GUIDELINE.md](GIT_GUIDELINE.md) | Branching, commit conventions & PR workflow |

---

## Legal Disclaimer

MediPay Agent is a legal reference assistant designed to surface relevant Vietnam Social Health Insurance (BHYT) regulations and hospital fee documents alongside verifiable source citations. Responses are provided for informational purposes only based on the currently indexed corpus and **do not constitute** formal legal advice, official Vietnam Social Security (BHXH) claim determinations, or medical guidance.
