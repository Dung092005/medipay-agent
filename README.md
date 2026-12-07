# MediPay Agent

**Trợ lý AI tra cứu pháp luật Bảo hiểm Y tế (BHYT) & giải thích viện phí dựa trên kiến trúc GraphRAG có kiểm chứng trích dẫn.**

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-Orchestration-1C3C3C)](https://www.langchain.com/langgraph)
[![Next.js](https://img.shields.io/badge/Next.js-16.3-000000?logo=nextdotjs&logoColor=white)](https://nextjs.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2F%20Supabase-336791?logo=postgresql&logoColor=white)](https://supabase.com/)
[![Qdrant](https://img.shields.io/badge/Qdrant-1.19-DC244C)](https://qdrant.tech/)
[![Neo4j](https://img.shields.io/badge/Neo4j-5.26-008CC1?logo=neo4j&logoColor=white)](https://neo4j.com/)
[![Redis](https://img.shields.io/badge/Redis-7.4%20%2F%20Upstash-DC382D?logo=redis&logoColor=white)](https://redis.io/)
[![Docker](https://img.shields.io/badge/Docker-Distroless-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)

[Tính năng nổi bật](#tính-năng-nổi-bật) · [Kiến trúc hệ thống](#kiến-trúc-hệ-thống) · [Dữ liệu & Release](#dữ-liệu--release-đang-phục-vụ) · [Cài đặt & Chạy Local](#cài-đặt--chạy-local) · [API Reference](#api-reference) · [Kiểm thử & Đánh giá](#kiểm-thử-chất-lượng--đánh-giá) · [Triển khai Production](#triển-khai-production--vận-hành) · [Tài liệu tham khảo](#tài-liệu-tham-khảo)

---

**Môi trường Production đang triển khai:**
- **Web App (Vercel):** `https://medipay-ai.vercel.app`
- **Backend API (Render):** `https://medipay-api-1u5t.onrender.com` (Swagger UI: `/docs` · Health: `/health` · Readiness: `/ready`)

> **Nguyên tắc cốt lõi:** *Chỉ trả lời từ bằng chứng pháp lý đã kiểm chứng trong release đang hoạt động — không có bằng chứng thì từ chối suy diễn (`NO_EVIDENCE_RESPONSE`), không tự bịa Điều/Khoản hay tỷ lệ chi trả.*

---

## Tính năng nổi bật

- **Multi-Channel Hybrid GraphRAG (`Seed → Expand → Re-retrieve → Verify`):**
  Kết hợp tra cứu số hiệu văn bản chính xác (Exact/Metadata), Full-Text Search (`tsvector`), Semantic Search (Qdrant HNSW, `text-embedding-3-small` 1536 chiều), Title/Operative recall, cây cấu trúc **PageIndex** (`Chương → Điều → Khoản → Điểm`) và mở rộng đồ thị **Neo4j** (`approved_evidence`). Neo4j chỉ dùng để định hướng quan hệ văn bản; mọi nội dung đưa vào LLM đều được **re-retrieve & hydrate trực tiếp từ PostgreSQL** kèm kiểm tra mã băm `input_sha256`.
- **Legal Hierarchy Reranking & Jurisdiction Routing:**
  Xếp hạng ứng viên theo thứ bậc hiệu lực pháp luật (`Luật > Nghị định > Văn bản hợp nhất > Thông tư > Địa phương`) và định tuyến phạm vi 2 tầng: tự động ưu tiên văn bản Trung ương cho các câu hỏi chính sách chung toàn quốc, hoặc ưu tiên văn bản Hà Nội / tỉnh được nêu khi hỏi về biểu giá và hỗ trợ địa phương.
- **Guardrail & Public Citation Contract:**
  Tự động lọc bỏ 100% mã định danh nội bộ (`EVIDENCE_ID`, `DOCUMENT_ID`, `CHUNK_ID`, `SHA-256`, khối suy luận ẩn). Endpoint SSE `/api/v1/chat/stream` chỉ phát sự kiện `final` sau khi toàn bộ bước xác minh bằng chứng và guardrail hoàn tất, kèm danh sách trích dẫn công khai và liên kết nguồn chính thức (`source_url`).
- **Redis L2 Cache & Distributed Protection (Fail-open):**
  Cache 2 tầng (**L1 RAM** + **L2 Redis** qua [redis_cache.py](src/integrations/redis_cache.py)) cho query `embedding`, `RetrievalBundle` (gắn theo `release_id`), và câu trả lời `low-risk` (loại trừ các intent `temporal`, `relational` và truy vấn yêu cầu xác minh bằng chứng). Kết hợp `RedisRateLimiter` (sliding-window Lua script) và `RedisCostQuota` (atomic Lua script) trong [limits.py](src/api/limits.py) với cơ chế tự lùi về RAM (`InMemoryRateLimiter` / `InMemoryCostQuota`) khi Redis gián đoạn.
- **Resilience & Zero-Downtime Cutover:**
  Trang bị `AsyncCircuitBreaker`, singleflight `asyncio.Lock` chống gọi trùng embedding, giới hạn dung lượng chunked request body (`MAX_REQUEST_BODY_BYTES`), và cơ chế cutover dữ liệu không gián đoạn qua Qdrant alias `medical_legal_active` kết hợp con trỏ `ops.active_release` trong PostgreSQL.
- **Ứng dụng Web & Admin Review Queue:**
  Giao diện **Next.js 16 + React 19** gồm landing page tĩnh ([web/app/route.ts](web/app/route.ts) → [web/public/landing.html](web/public/landing.html)), chat streaming hiển thị tiến trình từng bước (`started` → `retrieve_vectors` → `assemble_context` → `verify_evidence` → `generate` → `guardrail`), quản lý lịch sử hội thoại theo tài khoản (Firebase Auth / Google OAuth), và trang kiểm duyệt quản trị (`/admin/review`) có nhật ký audit.

---

## Kiến trúc hệ thống

```mermaid
flowchart TB
    User["Người dùng / Quản trị viên"] --> Web["Next.js 16 Web UI<br/>(Landing · Chat SSE · Admin Review)"]
    Web --> API["FastAPI Backend (src/main.py)<br/>Request-ID · Body Guard · Rate Limit · Cost Quota · Auth"]

    API --> Agent["LangGraph Agent (src/agents/graph.py)<br/>intake → extract_entities → retrieve_vectors →<br/>assemble_context → verify_evidence → generate → guardrail"]
    Agent --> Runtime["GraphRagRuntime (src/services/chat.py)<br/>L1 RAM Cache · L2 Redis Cache · Circuit Breaker · Singleflight"]

    Runtime --> PG[("PostgreSQL / Supabase<br/>Canonical Corpus · FTS · PageIndex<br/>Conversations · Review Queue")]
    Runtime --> QD[("Qdrant Vector DB<br/>Alias: medical_legal_active<br/>1536d HNSW")]
    Runtime --> NEO[("Neo4j Knowledge Graph<br/>approved_evidence<br/>Sửa đổi · Thay thế · Hướng dẫn")]
    Runtime --> RD[("Redis<br/>L2 Cache (Embedding / Bundle / Answer)<br/>Sliding-window Rate Limit & Cost Quota")]
    API -.-> RD

    Runtime --> LLM["LLM Provider<br/>Google Vertex AI (Gemini) / OpenAI-compatible"]
    Runtime --> EMB["Embedding Provider<br/>OpenRouter / OpenAI (text-embedding-3-small)"]
    API -.-> OBS["Observability<br/>Langfuse Tracing · Prometheus /metrics"]
```

### Vai trò của 4 hệ thống lưu trữ & bộ nhớ đệm

| Thành phần | Vai trò chính | Dịch vụ Production | Bản tự host Local (`docker-compose.yml`) |
| :--- | :--- | :--- | :--- |
| **PostgreSQL** | Kho dữ liệu gốc (*Source of Truth*): văn bản chuẩn, chunks, cấu trúc `legal_units` (PageIndex), Full-Text Search `tsvector`, hội thoại, hàng đợi duyệt | Supabase PostgreSQL | `postgres:16.4-alpine` (port `55432`) |
| **Qdrant** | Vector database phục vụ Semantic Search trên alias `medical_legal_active` | Qdrant Cloud | `qdrant/qdrant:v1.19.0` (port `56333`) |
| **Neo4j** | Knowledge Graph lưu quan hệ giữa các văn bản (`approved_evidence`) phục vụ bước Expand | Neo4j Aura | `neo4j:5.26-community` (ports `57474` / `57687`) |
| **Redis** | L2 Cache (embedding, retrieval bundle, low-risk answer) và Distributed Rate Limit / Cost Quota (fail-open sang RAM) | Upstash Redis (`rediss://`) | `redis:7.4-alpine` |

---

## Dữ liệu & Release đang phục vụ

Thông tin release đang phục vụ thực tế được ghi nhận tại [docs/SERVING_CORPUS.md](docs/SERVING_CORPUS.md):

| Thông số | Giá trị hiện tại |
| :--- | :--- |
| **Dataset / Release ID** | `snapshot-5dfc6bb64d046a1c` |
| **Thư mục corpus serving** | `data/clean/serving_p151_hanoi/` |
| **Số lượng văn bản** | `318` văn bản (`314` `answer_ready`; ~65 văn bản Trung ương + địa phương, có module Hà Nội) |
| **PostgreSQL chunks** | `~11,546` chunks |
| **Qdrant vectors** | `~10,112` vectors (`text-embedding-3-small`, `1536` chiều, alias `medical_legal_active`) |
| **Neo4j graph** | `318` nodes / `173` relationships |

### Quy trình phát hành dữ liệu (Offline Release Pipeline)

```text
CSV corpus (data/clean/serving_*)
   → build canonical snapshot
   → embed_snapshot (tạo embedding vectors)
   → ingest PostgreSQL (văn bản chuẩn, chunks, PageIndex, tsvector)
   → qdrant_release --activate (upload vector & chuyển alias medical_legal_active)
   → import Neo4j (nodes & edges theo cùng dataset_id)
   → align_release_registry (đồng bộ 3 projection = ready & kích hoạt ops.active_release)
```

---

## Công nghệ sử dụng

| Lớp hệ thống | Công nghệ & Thư viện chính |
| :--- | :--- |
| **Backend API** | Python 3.11+, FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2 (Async) + `asyncpg` |
| **AI & GraphRAG** | LangGraph, LangChain, Google GenAI / Vertex AI (`gemini-3.1-flash-lite`), OpenRouter / OpenAI Embeddings (`text-embedding-3-small`), `tiktoken` |
| **Database & Cache** | PostgreSQL 16 (Supabase), Qdrant `1.19.0`, Neo4j `5.26`, Redis `7.4` (`redis.asyncio`, `redis==5.3.1`) |
| **Frontend Web** | Next.js `16.3.2` (App Router), React `19.2`, TypeScript `5.7`, Firebase Web SDK `11.6`, GSAP `3.15` |
| **Auth & Observability** | Firebase Admin SDK, Google OAuth2 ID Token verification, Langfuse Tracing, Prometheus `/metrics` |
| **DevOps, Quality & Eval** | Docker (multi-stage `python:3.11-slim-bookworm` → `distroless/python3-debian12:nonroot`), Docker Compose, Render, Vercel, `uv`, `pytest`, `Ruff`, `ESLint`, `RAGAS 0.3.9` |

---

## Cấu trúc dự án

```text
.
├── src/                        # Backend FastAPI, LangGraph & GraphRAG runtime
│   ├── agents/                 # LangGraph state graph, nodes & system prompts
│   ├── api/                    # Routes (/chat, /chat/stream, /auth, /admin/reviews), rate limit, public contract
│   ├── application/            # Use-cases & LangGraph adapters
│   ├── db/                     # SQLAlchemy models, async session, GraphRepository
│   ├── domain/                 # Domain ports & claim verification models
│   ├── graph_rag/              # Chunking, extraction, ingestion & retrieval primitives
│   ├── integrations/           # Embeddings, Qdrant, Neo4j, Redis L2 cache, Langfuse
│   ├── models/                 # Pydantic schemas & graph models
│   ├── services/               # Chat runtime, circuit breaker, conversations, query rewrite, metrics
│   ├── config.py               # Settings & production contract validation
│   ├── main.py                 # FastAPI entrypoint, middleware, /health, /ready, /metrics
│   └── runtime_entrypoint.py   # Container entrypoint
├── web/                        # Frontend Next.js 16 (App Router)
│   ├── app/                    # route.ts (landing), /chat, /login, /admin/review
│   ├── components/             # Auth guard, OAuth bridge, Admin review UI components
│   ├── lib/                    # API client (SSE stream), AuthContext, Firebase client
│   └── public/                 # landing.html, brand assets & BHYT mockups
├── database/                   # Quản trị DB, schema, pipeline & cutover tools
│   ├── postgres/               # Forward/rollback SQL migrations & runner (DDL authority duy nhất)
│   ├── qdrant/                 # Hợp đồng Qdrant projection & release tools
│   ├── neo4j/                  # Graph importer & tests
│   ├── pipeline/               # Offline canonicalization, indexing & ingest
│   ├── corpus/                 # Build corpus, parity checks, backup/restore, ablation scripts
│   ├── audit/                  # Công cụ audit dữ liệu read-only
│   └── firebase/               # Helper xác thực phía client
├── packages/corpus_pipeline/   # Package xử lý canonical, PageIndex & bóc tách bảng biểu
├── eval/                       # Harness đánh giá (golden_eval, bhyt_eval, custom_bhxh_eval) & kết quả
├── tests/                      # Unit, API, agent, DB, integration, answer-quality & red-team tests
├── scripts/                    # Kiểm tra env/deploy contract, smoke-test Redis/Qdrant, build corpus
├── ops/                        # Runbooks (deploy, observability, restore, secret rotation) & Prometheus alerts
├── requirements/               # Split lockfiles: runtime, dev, migrate, pipeline (.in / .lock)
├── docs/                       # Tài liệu thuyết trình, corpus serving, hướng dẫn Qdrant & Redis
├── data/                       # Dữ liệu corpus & benchmark (clean/, eval/)
├── presentation/               # Tài liệu trình bày & demo
├── docker-compose.yml          # Stack local-full (Postgres, Qdrant, Neo4j, Redis, Migrate, API, Web)
├── Dockerfile                  # Production multi-stage Distroless image cho Backend API
├── render.yaml                 # Blueprint cấu hình Render cho medipay-api
└── Makefile                    # Tập lệnh chuẩn hóa dev, check, build, deploy contract
```

---

## Cài đặt & Chạy Local

### Yêu cầu hệ thống

- **Python `3.11+`** và **`uv`** (khuyến nghị) hoặc `pip`
- **Node.js `20+`** và `npm`
- **Docker & Docker Compose** (nếu chạy toàn bộ stack container `local-full`)

### Cách 1: Chạy Full-Stack bằng Docker Compose (`local-full`)

Khởi chạy trọn bộ **PostgreSQL + Qdrant + Neo4j + Redis + Migrate + Backend API + Frontend Web**:

1. Tạo file `.env` từ mẫu:
   ```bash
   cp .env.example .env
   ```
   *(Điền các biến provider AI cần thiết như `OPENAI_API_KEY` hoặc cấu hình Google Vertex AI và Firebase trong `.env`.)*

2. Khởi chạy toàn bộ dịch vụ:
   ```bash
   make dev
   # Hoặc chạy trực tiếp:
   docker compose --profile local-full up -d --build
   ```

3. Kiểm tra trạng thái hệ thống:
   - Web UI: `http://localhost:3000`
   - Backend API: `http://localhost:8000` (Swagger: `http://localhost:8000/docs`)
   - Health & Readiness: `make health` (hoặc gọi `GET /health` và `GET /ready`)
   - Dừng stack: `make down`

### Cách 2: Chạy trực tiếp trên máy (Dev Mode)

<details>
<summary><strong>Hướng dẫn cho Windows (PowerShell)</strong></summary>

1. Tạo môi trường ảo Python 3.11 và cài dependency từ lockfile:
   ```powershell
   uv venv --python 3.11 .venv
   uv pip install --python .\.venv\Scripts\python.exe --require-hashes -r requirements\dev.lock
   npm --prefix web ci
   ```

2. Tạo file môi trường:
   ```powershell
   Copy-Item .env.example .env
   Copy-Item web\.env.example web\.env.local
   ```
   Sau đó cập nhật thông tin kết nối DB/LLM/Firebase trong `.env` và `web\.env.local`.

3. Kiểm tra hợp đồng biến môi trường và khởi chạy Backend + Frontend:
   ```powershell
   .\.venv\Scripts\python.exe scripts\check_env_contract.py --env-file .env --mode local

   # Terminal 1 — Backend API
   .\.venv\Scripts\python.exe -m uvicorn src.main:app --host 0.0.0.0 --port 8000 --reload

   # Terminal 2 — Frontend Web
   npm --prefix web run dev
   ```

</details>

<details>
<summary><strong>Hướng dẫn cho Linux / macOS (Makefile)</strong></summary>

```bash
cp .env.example .env
cp web/.env.example web/.env.local

# Cài đặt toàn bộ Python (.venv từ requirements/dev.lock) + Node dependencies + kiểm tra .env
make setup

# Terminal 1 — Backend API
uv run uvicorn src.main:app --host 0.0.0.0 --port 8000 --reload

# Terminal 2 — Frontend Web
npm --prefix web run dev
```

</details>

### Biến môi trường chính

Xem danh sách đầy đủ tại [.env.example](.env.example) và [web/.env.example](web/.env.example).

| Nhóm | Biến tiêu biểu | Ghi chú |
| :--- | :--- | :--- |
| **App & Guard** | `APP_ENV`, `CORS_ORIGINS`, `MAX_REQUEST_BODY_BYTES`, `ALLOW_GUEST_ACCESS` | `production` bắt buộc cấu hình đủ DB, auth, explicit CORS và `METRICS_TOKEN`. |
| **PostgreSQL** | `RUNTIME_DATABASE_URL`, `DATABASE_URL`, `MIGRATION_DATABASE_URL` | API dùng `RUNTIME_DATABASE_URL`/`DATABASE_URL`; DDL chỉ chạy qua `MIGRATION_DATABASE_URL`. |
| **Qdrant & Neo4j** | `QDRANT_URL`, `QDRANT_API_KEY`, `QDRANT_COLLECTION`, `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD` | Alias mặc định là `medical_legal_active`. Xem thêm [docs/QDRANT_SETUP.md](docs/QDRANT_SETUP.md). |
| **Redis (Tùy chọn)** | `REDIS_URL`, `RATE_LIMIT_REDIS_URL`, `REDIS_CACHE_TTL_SECONDS`, `REDIS_SOCKET_TIMEOUT_SECONDS` | `effective_redis_url` ưu tiên `REDIS_URL`, nếu trống lấy `RATE_LIMIT_REDIS_URL`. Để trống vẫn chạy bình thường (fallback về RAM). Xem [docs/REDIS_SETUP.md](docs/REDIS_SETUP.md). |
| **LLM & Embedding** | `LLM_PROVIDER`, `MODEL_NAME`, `GOOGLE_PROJECT_ID`, `GOOGLE_LOCATION`, `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `EMBEDDING_API_KEY`, `EMBEDDING_MODEL` | Mặc định production dùng Google Vertex AI (`gemini-3.1-flash-lite`) và OpenRouter (`openai/text-embedding-3-small`, 1536 dims). |
| **Auth & Monitoring** | `FIREBASE_SERVICE_ACCOUNT_JSON`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `METRICS_TOKEN` | Không bao giờ đưa `FIREBASE_SERVICE_ACCOUNT_JSON` hoặc secret key vào frontend `web/`. |
| **Frontend (`web/`)** | `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_FIREBASE_*` | Chỉ chứa cấu hình public phía client. |

---

## API Reference

Tài liệu OpenAPI tương tác được phục vụ tại `/docs` khi chạy API.

### System & Health

| Method | Endpoint | Mô tả |
| :--- | :--- | :--- |
| `GET` | `/` | Thông tin cơ bản và liên kết `/docs`, `/health`, `/ready` |
| `GET` | `/health` | Liveness probe trả về trạng thái process & `APP_ENV` |
| `GET` | `/ready` | Readiness probe kiểm tra `llm`, `embedding`, `database`, `qdrant`, `neo4j` (trả `503` nếu degraded) |
| `GET` | `/metrics` | Prometheus metrics (production yêu cầu header `Authorization: Bearer <METRICS_TOKEN>`) |

### Agent (GraphRAG)

| Method | Endpoint | Auth | Mô tả |
| :--- | :--- | :---: | :--- |
| `POST` | `/api/v1/chat` | Bearer Token | Trả lời đồng bộ kèm danh sách `citations` đã lọc public contract |
| `POST` | `/api/v1/chat/stream` | Bearer Token | Stream tiến trình qua Server-Sent Events (`status` → `final` → `done`) |
| `POST` | `/api/v1/analyze` | Bearer Token | Endpoint phân tích tương thích cho truy vấn đơn lượt |
| `GET` | `/api/v1/status` | Public | Kiểm tra trạng thái LangGraph GraphRAG agent |

### Auth, Hội thoại & Admin Review Queue

| Method | Endpoint | Quyền | Mô tả |
| :--- | :--- | :---: | :--- |
| `GET` | `/api/v1/auth/me` | User | Lấy hồ sơ người dùng hiện tại từ bảng `users` |
| `POST` | `/api/v1/auth/register` | User | Đăng ký / đồng bộ user từ Firebase token |
| `GET` | `/api/v1/auth/conversations` | User | Danh sách hội thoại gần nhất của người dùng |
| `GET` | `/api/v1/auth/conversations/{conversation_id}/turns` | User | Lịch sử các lượt hỏi-đáp trong hội thoại |
| `DELETE` | `/api/v1/auth/conversations/{conversation_id}` | User | Xóa hội thoại thuộc quyền sở hữu của user |
| `GET` | `/api/v1/auth/admin/reviews` | Admin | Liệt kê hàng đợi kiểm duyệt (`status`, `domain`) |
| `GET` | `/api/v1/auth/admin/reviews/{review_id}` | Admin | Xem chi tiết item kiểm duyệt kèm nhật ký `review_audit_events` |
| `PATCH` | `/api/v1/auth/admin/reviews/{review_id}` | Admin | Phê duyệt / từ chối item và ghi log audit |

### Ví dụ gọi API nhanh

```bash
# Kiểm tra API & phụ thuộc
curl -s http://localhost:8000/health
curl -s http://localhost:8000/ready

# Gửi câu hỏi BHYT tới /api/v1/chat
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <FIREBASE_OR_GOOGLE_ID_TOKEN>" \
  -d '{
    "message": "Mức hưởng BHYT khi khám chữa bệnh trái tuyến tại bệnh viện tuyến tỉnh được quy định như thế nào?"
  }'
```

Luồng sự kiện SSE từ `POST /api/v1/chat/stream` luôn bảo đảm trình tự an toàn:
`event: status` (`started` → `retrieve_vectors` → `assemble_context` → `verify_evidence` → `generate` → `guardrail`) → `event: final` *(chỉ phát khi đã qua guardrail)* → `event: done`.

---

## Kiểm thử, Chất lượng & Đánh giá

### 1. Quality Gates & Unit / Integration Tests

Chạy toàn bộ kiểm tra chất lượng (env contract, Ruff lint, ESLint, Next.js typegen/typecheck, pytest cho `tests/`, `database/*/tests`, `eval/test_*.py` và `compileall`):

```bash
make check
```

Hoặc chạy riêng các test trọng tâm trên Windows / Linux:

```bash
# Test Redis L2 Cache, Fail-open Rate Limit fallback & Chat Runtime
pytest tests/test_integrations/test_redis.py tests/test_services/test_limits.py tests/test_services/test_chat.py -v

# Smoke-test kết nối thật tới Redis & Qdrant (đọc từ .env)
python scripts/verify_redis_connection.py
python scripts/verify_qdrant_connection.py
```

### 2. Đánh giá chất lượng GraphRAG (RAGAS Evaluation)

Bộ đánh giá trong [eval/](eval/README.md) sử dụng môi trường ảo tách biệt `.eval-ragas-venv` (`ragas==0.3.9`) nhằm không ảnh hưởng dependency runtime, chấm điểm ở chế độ read-only với ngưỡng đạt **`0.60`** trên các chỉ số *faithfulness, response relevancy, context precision, context recall, factual correctness* và behavioral gates:

```powershell
# Tạo venv riêng cho RAGAS (chỉ cần chạy một lần)
python -m venv .eval-ragas-venv
.\.eval-ragas-venv\Scripts\python.exe -m pip install "ragas==0.3.9" "langchain-openai<1"

# Chạy đánh giá live read-only trên tập golden dataset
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

## Triển khai Production & Vận hành

- **Backend ([Dockerfile](Dockerfile), [render.yaml](render.yaml)):** Build multi-stage từ `python:3.11-slim-bookworm` sang `gcr.io/distroless/python3-debian12:nonroot`, chạy quyền non-root, root filesystem chỉ đọc (`read_only: true`) trên Render.
- **Frontend ([web/vercel.json](web/vercel.json)):** Next.js App Router triển khai trên Vercel.
- **Kiểm tra hợp đồng trước khi deploy:**
  ```bash
  make env-check-production
  make deploy-contract
  make render-validate
  ```
- **Giám sát & Cảnh báo:** Metrics Prometheus tại `/metrics` (bảo vệ bằng `METRICS_TOKEN`), quy tắc cảnh báo mẫu tại [ops/monitoring/prometheus-alerts.yml](ops/monitoring/prometheus-alerts.yml) và tracing chi tiết từng node LangGraph qua Langfuse.
- **Runbooks vận hành:**
  - Triển khai & Rollback: [ops/runbooks/deploy.md](ops/runbooks/deploy.md)
  - Giám sát & Metrics: [ops/runbooks/observability.md](ops/runbooks/observability.md)
  - Sao lưu & Khôi phục DB: [ops/runbooks/restore.md](ops/runbooks/restore.md)
  - Xoay vòng Secret: [ops/runbooks/secret-rotation.md](ops/runbooks/secret-rotation.md)

---

## Tài liệu tham khảo

| Tài liệu | Nội dung |
| :--- | :--- |
| [MEDIPAY_ARCHITECTURE_EASY.md](MEDIPAY_ARCHITECTURE_EASY.md) | Giải thích kiến trúc trực quan, dễ hiểu trong 5 phút |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Tài liệu kiến trúc kỹ thuật đầy đủ |
| [ARCHITECTURE_MEDIPAY_CURRENT.md](ARCHITECTURE_MEDIPAY_CURRENT.md) | Chi tiết kiến trúc hệ thống hiện hành |
| [SYSTEM_ARCHITECTURE_AND_STATUS.md](SYSTEM_ARCHITECTURE_AND_STATUS.md) | Tổng hợp trạng thái môi trường cloud & các bản sửa lỗi chính |
| [docs/HUONG_DAN_THUYET_TRINH.md](docs/HUONG_DAN_THUYET_TRINH.md) | Hướng dẫn đọc hiểu toàn bộ hệ thống & thuyết trình nhóm |
| [docs/SERVING_CORPUS.md](docs/SERVING_CORPUS.md) | Số liệu release corpus đang phục vụ & logic routing địa phương |
| [docs/REDIS_SETUP.md](docs/REDIS_SETUP.md) | Hướng dẫn cài đặt Upstash Redis, L2 cache & rate limit |
| [docs/QDRANT_SETUP.md](docs/QDRANT_SETUP.md) | Hướng dẫn cấu hình Qdrant Cloud & alias |
| [database/README.md](database/README.md) | Quy ước ranh giới schema, migrations & release projection |
| [eval/README.md](eval/README.md) | Hướng dẫn chạy benchmark RAGAS & đọc báo cáo đánh giá |
| [GIT_GUIDELINE.md](GIT_GUIDELINE.md) | Quy ước nhánh, commit message & quy trình Pull Request |

---

## Lưu ý pháp lý

MediPay Agent là công cụ hỗ trợ tra cứu văn bản quy phạm pháp luật về Bảo hiểm Y tế và viện phí kèm trích dẫn nguồn đối chiếu. Nội dung phản hồi mang tính chất tham khảo dựa trên bộ dữ liệu hiện hành của hệ thống và **không thay thế** tư vấn pháp lý chính thức, quyết định giám định của cơ quan BHXH hay chỉ định chuyên môn y tế.
