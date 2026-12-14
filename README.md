# DocuVault AI — Enterprise Document Intelligence & Hybrid RAG Workbench

[![Enterprise CI/CD Pipeline](https://github.com/myousufsiddiqi/DocuVault-Enterprise-RAG/actions/workflows/ci-cd.yml/badge.svg)](https://github.com/myousufsiddiqi/DocuVault-Enterprise-RAG/actions/workflows/ci-cd.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Async-009688?logo=fastapi&logoColor=white)
![PostgreSQL 16 + pgvector](https://img.shields.io/badge/PostgreSQL_16-pgvector_HNSW-4169E1?logo=postgresql&logoColor=white)
![Redis 7](https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white)
![Celery](https://img.shields.io/badge/Celery-Async_Workers-37814A?logo=celery&logoColor=white)
![Angular 19 Zoneless](https://img.shields.io/badge/Angular_19-Zoneless_Signals-DD0031?logo=angular&logoColor=white)
![Zero Cost Stack](https://img.shields.io/badge/AI_Cost-$0.00_Free_Tier-10B981)

A production-grade, **zero-disk I/O** Document Intelligence & Hybrid Retrieval-Augmented Generation (RAG) platform engineered for financial, legal, and compliance workflows. Instead of maintaining fragmented vector stores and search clusters, DocuVault AI unifies **multimodal Vision OCR** (digital PDFs, scanned PDFs, and handwritten/camera photos), **deterministic LLM extraction**, **dense vector similarity (`pgvector` HNSW)**, **sparse lexical search (`TSVECTOR` + GIN)**, **Redis semantic caching**, **local neural reranking**, and **AI-guided grounded Q&A** inside a single ACID-compliant PostgreSQL 16 architecture—paired with an **Angular 19 Zoneless** interactive workbench.

## Core Capabilities (Dual-Track Architecture)

### Track A — Deterministic Structured Extraction & Zero-Disk Vision OCR
* **Strict Pydantic v2 Contracts (`Instructor` JSON Mode + Groq LPU):** Extracts typed relational payloads (invoices, line items, discounts, taxes, totals) directly into PostgreSQL `JSONB`.
* **Zero-Disk Gemini Vision OCR (`gemini-3.5-flash-lite`):** Digital PDFs parse locally with PyMuPDF (`0` vision tokens), while handwritten images, camera captures (`.png`/`.jpg`/`.webp`), and scanned PDFs are transcribed directly in RAM with Pillow EXIF auto-rotation and 2048px downscaling.
* **Self-Healing Arithmetic Reflection Loop:** Automatically audits `qty * unit_price == line_total`, `sum(line_items) == subtotal`, and `subtotal + tax - discount == grand_total`. If an LLM produces an arithmetic mismatch, the validation error is injected back into the prompt context for autonomous self-correction.
* **Resilient Non-Invoice Audit & SHA-256 Deduplication:** Gracefully flags non-financial PDFs (`validation_passed=False`) with zero wasted retries and reuses verified tenant extractions (`0` Groq tokens) on identical re-uploads.

### Track B — 4-Stage Hybrid RAG & Grounded AI Q&A (`/ask`)
1. **Redis Semantic Caching:** Compares incoming query embeddings against cached queries (`>= 0.95` cosine similarity) for sub-10ms repeat retrieval and `0`-token Q&A hits.
2. **AI Query Understanding & Rewriting:** For **Ask AI** (`POST /api/v1/documents/ask`), Groq normalizes typos, broken grammar, and abbreviations into a clean search query before retrieval.
3. **Dense + Sparse Hybrid Search:** Combines local CPU **FastEmbed** (`BAAI/bge-small-en-v1.5`, 384d ONNX) against PostgreSQL `pgvector` **HNSW** with native PostgreSQL `TSVECTOR` + **GIN** (`websearch_to_tsquery`) fused via **Reciprocal Rank Fusion (RRF `k=60`)**.
4. **FlashRank Cross-Encoder & Cited Synthesis:** Re-scores candidates locally on CPU (`ms-marco-MiniLM-L-12-v2`), filters out near-zero relevance noise (`< 0.01`), and feeds only Top-K verified chunks to Groq for concise `[Page X]`-cited answers.

---

## System Architecture & Data Flow

```mermaid
flowchart TB
    subgraph Client ["Frontend Layer (Angular 19 Zoneless + Signals)"]
        UI["Split-Screen Workbench UI + Camera Scan (Tailwind CSS)"]
    end

    subgraph Gateway ["API Gateway (FastAPI Async)"]
        Ingest["POST /api/v1/documents/ingest (1MB RAM Stream, 30MB Ceiling)"]
        Status["GET /api/v1/documents/status/{task_id}"]
        Search["POST /api/v1/documents/search (X-Tenant-ID Scoped)"]
        Ask["POST /api/v1/documents/ask (AI Query Rewrite + Grounded Q&A)"]
    end

    subgraph Ephemeral ["Volatile RAM-Only Layer (Redis 7: --save '' --appendonly no)"]
        Buffer[("Upload RAM Buffer (3600s TTL)")]
        SemCache[("Semantic Search & Q&A Cache (>=0.95)")]
    end

    subgraph Worker ["Async Processing Layer (Celery Worker)"]
        PyMuPDF["PyMuPDF Layout Parser (Digital PDFs — 0 Vision Tokens)"]
        VisionOCR["Gemini Vision OCR Fallback (Images & Scanned PDFs)"]
        TrackA["Track A: Instructor JSON + Pydantic Reflection Loop"]
        Chunk["LangChain Recursive Splitter (800/150)"]
        Embed["FastEmbed ONNX CPU (384d)"]
    end

    subgraph Retrieval ["Hybrid Search Cascade"]
        HNSW["pgvector HNSW Cosine Index"]
        GIN["PostgreSQL GIN TSVECTOR Index"]
        RRF["Reciprocal Rank Fusion (k=60)"]
        FlashRank["FlashRank Cross-Encoder (CPU, Noise Filter >=0.01)"]
    end

    subgraph Storage ["Single-Engine Database (PostgreSQL 16 + RLS)"]
        DB[("PostgreSQL 16 + pgvector\nMulti-Tenant RLS Policies")]
    end

    subgraph LLM ["Inference Tier (Free Tier)"]
        Groq["Groq LPU Cloud (openai/gpt-oss-120b)"]
        Gemini["Google AI Studio (gemini-3.5-flash-lite)"]
    end

    UI -- "202 Accepted" --> Ingest
    Ingest --> Buffer
    Buffer --> PyMuPDF
    Buffer -. "Image / Scanned PDF" .-> VisionOCR
    VisionOCR <-->|"In-Memory Base64 OCR"| Gemini
    PyMuPDF & VisionOCR --> TrackA
    PyMuPDF & VisionOCR --> Chunk --> Embed
    TrackA <-->|"Self-Healing Math Audit"| Groq
    TrackA & Embed -- "Atomic Tenant Transaction" --> DB
    UI -. "Poll Progress" .-> Status

    UI --> Search
    UI --> Ask
    Search & Ask --> SemCache
    Ask -. "Stage 1: Typo & Intent Rewrite" .-> Groq
    SemCache -. "Cache Miss" .-> HNSW & GIN
    DB --> HNSW & GIN
    HNSW & GIN --> RRF --> FlashRank
    FlashRank --> UI
    FlashRank -- "Top-K Cited Chunks" --> Groq
    Groq -- "[Page X] Grounded Answer" --> UI
```

---

## Security, Zero-Disk Compliance & Documentation

DocuVault AI is architected for **SOC 2 Type II** and **GDPR** compliance:
* **Zero-Disk In-Memory Processing:** Uploaded PDFs and images are streamed in 1 MB RAM chunks (with a hard 30 MB HTTP 413 circuit breaker), buffered ephemerally in volatile RAM-only Redis (`--save "" --appendonly no`, no disk volume), parsed directly from memory via PyMuPDF/Pillow, and evicted in a `finally` block. Zero application-level files are written to host disk (volatile RAM-only Redis + in-memory PyMuPDF/Pillow streams).
* **Multi-Tenant Isolation & PostgreSQL RLS:** Every API endpoint and database query enforces `X-Tenant-ID` UUID scoping, sets PostgreSQL transaction-local context via `SELECT set_config('app.current_tenant_id', :tenant_id, true)`, and enforces PostgreSQL Row-Level Security (`ENABLE ROW LEVEL SECURITY` + `CREATE POLICY` across `documents`, `document_chunks`, and `document_extractions` in `backend/app/database.py`).
* **GDPR Right to Erasure:** `DELETE /api/v1/documents/{document_id}` cascades across metadata, vector chunks, and extractions in one ACID transaction.

| Document | Description |
| :--- | :--- |
| **[Zero-Disk Compliance Whitepaper](docs/zero-disk-compliance-whitepaper.md)** | Full SOC 2 Type II / GDPR mapping, RAM bounds, and auditor verification procedures. |
| **[OpenAPI 3.1 API Contracts](docs/api-contracts.md)** | Complete endpoint specifications, `X-Tenant-ID` headers, `curl` examples, and JSON schemas. |

---

## Performance Benchmarks (CPU-Only Free Tier — Typical Stage Estimates)

| Pipeline Stage | Engine / Hardware | Typical Latency | API Cost |
| :--- | :--- | :---: | :---: |
| **In-Memory PDF Parsing** | PyMuPDF (`pymupdf`) RAM stream | `< 25 ms` | `$0.00` |
| **Dense Vector Embedding** | FastEmbed (`bge-small-en-v1.5`, 384d ONNX) | `~45 ms` | `$0.00` |
| **Hybrid SQL Search (HNSW + GIN)** | PostgreSQL 16 + `pgvector` | `10 – 25 ms` | `$0.00` |
| **Neural Cross-Encoder Rerank** | FlashRank (`ms-marco-MiniLM-L-12-v2`) | `~15 ms` | `$0.00` |
| **Redis Semantic Cache Hit** | Redis 7 (`>= 0.95` cosine similarity) | `< 10 ms` | `$0.00` |
| **Structured Ledger Extraction** | Groq LPU + Instructor + Pydantic v2 | `1.3 – 3.5 s` | `$0.00` |

### Verified Live Benchmarks (Groq `openai/gpt-oss-120b`)

| Test Scenario | Latency | Exact Token Usage | API Calls / Retries | Validation Status |
| :--- | :---: | :---: | :---: | :---: |
| **Invoice PDF (`INV-2026-9901`)** | `2415.7 ms` | `519 prompt / 360 completion` | `1 call / 0 retries` | `validation_passed=True` |
| **Non-Invoice PDF** | `1218.1 ms` | `428 prompt / 241 completion` | `1 call / 0 retries` | `validation_passed=False` (zero wasted retries) |
| **Duplicate Tenant Upload (SHA-256 hit)** | `0.0 ms` (LLM) | `0 Groq tokens` | `0 calls / 0 retries` | Reused stored extraction |
| **Typo-Heavy Grounded Q&A (`/ask`)** | `1507.3 ms` | `450 prompt / 237 completion` | `2 calls (rewrite + answer)` | `grounded=True`, `[Page 2]` cited |

---

## Quickstart

### Option 1: Production Multi-Container Stack (Docker Compose)
1. **Configure Environment:**
   ```bash
   cp .env.example .env
   # Add your free Groq API key (https://console.groq.com) and Gemini API key (https://aistudio.google.com) for Vision OCR
   ```
2. **Launch PostgreSQL 16 (`pgvector`), Redis 7, FastAPI Backend & Celery Worker:**
   ```bash
   docker compose up --build -d
   ```
3. **Verify System Health:**
   ```bash
   curl http://localhost:8000/api/v1/health
   ```
4. **Launch Angular 19 Workbench UI:**
   ```bash
   cd frontend
   npm ci
   npm start
   # Open http://localhost:4200
   ```

### Option 2: Local Hybrid Development
```bash
# 1. Start infrastructure containers only
docker compose up -d db redis

# 2. Run FastAPI backend & Celery worker
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
# In a second terminal:
celery -A app.core.celery_app.celery_app worker --loglevel=info
```

---

## Environment Configuration

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `POSTGRES_SERVER` / `POSTGRES_PORT` | `db` / `5432` | PostgreSQL 16 + `pgvector` host & port |
| `REDIS_URL` | `redis://redis:6379/0` | Celery broker, ephemeral upload buffer & semantic cache |
| `DEFAULT_TENANT_ID` | `00000000-...-0001` | Default fallback UUID when `X-Tenant-ID` is omitted |
| `GROQ_API_KEY` | `""` | Free-tier Groq API key for Track A extraction & Grounded Q&A |
| `GROQ_EXTRACTION_MODEL` | `openai/gpt-oss-120b` | Primary structured extraction & Q&A model with auto-fallback |
| `GEMINI_API_KEY` | `""` | Optional Google AI Studio key for handwritten/scanned Vision OCR |
| `GEMINI_VISION_MODEL` | `gemini-3.5-flash-lite` | Zero-disk Vision OCR model for images and scanned PDFs |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | Local FastEmbed ONNX model (384 dimensions) |
| `RERANK_MODEL` | `ms-marco-MiniLM-L-12-v2` | Local FlashRank Cross-Encoder model |
| `SEMANTIC_CACHE_THRESHOLD` | `0.95` | Minimum cosine similarity for Redis cache hits |

---

## Testing & CI/CD

Every push and pull request to `main` executes [`.github/workflows/ci-cd.yml`](.github/workflows/ci-cd.yml) with two parallel jobs:
* **Backend CI:** Python 3.12, `ruff` AST linting (`E, F, W`), and **17 Pytest tests** (strict/resilient Pydantic arithmetic tests, in-memory PDF/chunking tests, PostgreSQL RLS initialization, Gemini Vision OCR, AI-guided grounded Q&A, and mocked Redis/PostgreSQL/Celery integration tests).
* **Frontend CI:** Node.js 20, `npm ci`, and Angular 19 production bundle build (`npm run build`).

Run locally:
```bash
# Backend lint & tests
cd backend
ruff check . --select=E,F,W --ignore=E501
PYTHONPATH=. pytest tests/ -v

# Frontend build
cd frontend
npm run build
```

---

## Repository Structure

```text
DocuVault AI/
├── .github/workflows/
│   └── ci-cd.yml                            # Concurrent Backend + Frontend GitHub Actions CI/CD
├── docs/
│   ├── zero-disk-compliance-whitepaper.md   # SOC 2 Type II & GDPR Zero-Disk Architecture Whitepaper
│   └── api-contracts.md                     # OpenAPI 3.1 Specification & curl Reference
├── backend/
│   ├── Dockerfile                           # Python 3.12-slim production image
│   ├── requirements.txt                     # Pinned async FastAPI, pgvector, Celery, FastEmbed, FlashRank
│   ├── app/
│   │   ├── main.py                          # FastAPI entry point, CORS, telemetry & /health probe
│   │   ├── database.py                      # Async SQLAlchemy 2.0 pool, tenant set_config() & PostgreSQL RLS policies
│   │   ├── api/v1/endpoints/documents.py    # Async 202 /ingest, /status, /search, /ask, CRUD endpoints
│   │   ├── core/                            # Pydantic Settings, pooled Redis client & Celery broker config
│   │   ├── models/document.py               # Multi-tenant ORM models (HNSW + GIN indexes)
│   │   ├── schemas/                         # Dual-phase reflection schemas, search, Q&A & telemetry contracts
│   │   ├── services/                        # PyMuPDF, Vision OCR, Chunking, FastEmbed, FlashRank, Extractor, RAG, QA
│   │   └── tasks/ingest_tasks.py            # Celery worker pipeline (NullPool) with Redis RAM eviction
│   └── tests/                               # 17 unit & mocked Redis/Postgres/RLS/Vision/Q&A test suites
├── frontend/                                # Angular 19 Zoneless SPA (Signals + Tailwind CSS)
├── docker-compose.yml                       # PostgreSQL 16 (pgvector), volatile RAM-only Redis 7 (--save "" --appendonly no), FastAPI & Celery
└── .env.example                             # Template environment configuration
```
