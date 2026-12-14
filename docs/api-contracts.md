# DocuVault AI: Production API Contracts & OpenAPI 3.1 Specification

**Specification Version:** 1.0.0  
**OpenAPI Standard:** 3.1.0  
**Base URL:** `http://localhost:8000/api/v1` (Local) | `https://api.docuvault.ai/api/v1` (Production)  
**Authentication & Scoping:** Multi-Tenant Isolation via `X-Tenant-ID` UUID Header  

---

## 1. Global Request Headers

All requests to the DocuVault AI API accept the following standardized headers:

| Header Name | Type | Required | Description |
| :--- | :--- | :---: | :--- |
| `X-Tenant-ID` | `string (uuid)` | Optional | Tenant UUID for multi-tenant isolation. If omitted, the request executes within the default tenant environment (`00000000-0000-0000-0000-000000000001`). |
| `Accept` | `string` | Optional | `application/json` |
| `Content-Type` | `string` | Required for POST | `multipart/form-data` for file ingestion; `application/json` for search. |

---

## 2. Ingestion & Extraction API

### `POST /api/v1/documents/ingest`
Accepts an enterprise PDF or handwritten/photo image (`.pdf`, `.png`, `.jpg`, `.jpeg`, `.webp`) in-memory, enforces the 30 MB security ceiling, buffers the byte stream into volatile Redis RAM, and triggers the asynchronous Celery pipeline (PyMuPDF or Gemini Vision OCR -> Track A Structured Extraction + Track B Vectorization).

* **Protocol:** HTTP/1.1 or HTTP/2
* **Method:** `POST`
* **Content-Type:** `multipart/form-data`
* **Response Status Codes:**
  * `202 Accepted` — Document queued for asynchronous ingestion.
  * `400 Bad Request` — Unsupported file format or empty file payload.
  * `413 Payload Too Large` — File exceeds the 30 MB memory threshold.
  * `500 Internal Server Error` — Redis buffer failure.

#### Request Parameters (Multipart Form)
| Parameter | Type | Required | Description |
| :--- | :--- | :---: | :--- |
| `file` | `binary (PDF / PNG / JPG / WEBP)` | **Required** | Raw PDF or image byte stream. Max size: 31,457,280 bytes (30 MB). |

#### Production `curl` Example
```bash
curl -X POST "http://localhost:8000/api/v1/documents/ingest" \
     -H "X-Tenant-ID: a1b2c3d4-e5f6-7a8b-9c0d-1e2f3a4b5c6d" \
     -F "file=@/path/to/enterprise_invoice.pdf;type=application/pdf"
```

#### JSON Response Payload (`202 Accepted`)
```json
{
  "task_id": "7f8e9d0a-1b2c-3d4e-5f6a-7b8c9d0e1f2a",
  "tenant_id": "a1b2c3d4-e5f6-7a8b-9c0d-1e2f3a4b5c6d",
  "filename": "enterprise_invoice.pdf",
  "file_size_bytes": 164280,
  "status": "ACCEPTED",
  "message": "Document accepted for asynchronous ingestion. Poll /api/v1/documents/status/{task_id} for progress."
}
```

---

### `GET /api/v1/documents/status/{task_id}`
Polls the execution state, telemetry, and output payload of an asynchronous ingestion task.

* **Method:** `GET`
* **Response Status Codes:** `200 OK`, `404 Not Found`

#### Production `curl` Example
```bash
curl -X GET "http://localhost:8000/api/v1/documents/status/7f8e9d0a-1b2c-3d4e-5f6a-7b8c9d0e1f2a" \
     -H "X-Tenant-ID: a1b2c3d4-e5f6-7a8b-9c0d-1e2f3a4b5c6d"
```

#### JSON Response Payload (`200 OK` - Completed Task)
```json
{
  "task_id": "7f8e9d0a-1b2c-3d4e-5f6a-7b8c9d0e1f2a",
  "status": "SUCCESS",
  "step": "completed",
  "progress_percent": 100,
  "result": {
    "status": "COMPLETED",
    "task_id": "7f8e9d0a-1b2c-3d4e-5f6a-7b8c9d0e1f2a",
    "tenant_id": "a1b2c3d4-e5f6-7a8b-9c0d-1e2f3a4b5c6d",
    "document_id": "e4f5a6b7-c8d9-0e1f-2a3b-4c5d6e7f8a9b",
    "filename": "enterprise_invoice.pdf",
    "file_size_bytes": 164280,
    "page_count": 4,
    "total_chunks": 19,
    "validation_passed": true,
    "extraction_validation_passed": true,
    "extraction": {
      "invoice_number": "INV-2025-8842",
      "invoice_date": "2025-10-24",
      "due_date": "2025-11-24",
      "vendor_name": "Apex Cloud Infrastructure Inc.",
      "vendor_address": "450 Silicon Avenue, San Jose, CA",
      "customer_name": "Quantum Dynamics Global Ltd.",
      "customer_address": "100 Financial Way, New York, NY",
      "line_items": [
        {
          "description": "High-Performance GPU Compute Node (A100)",
          "quantity": 4.0,
          "unit_price": 1250.0,
          "total": 5000.0
        },
        {
          "description": "Enterprise Priority Support SLA (24/7)",
          "quantity": 1.0,
          "unit_price": 1500.0,
          "total": 1500.0
        },
        {
          "description": "Multi-Region High-Availability Gateway",
          "quantity": 2.0,
          "unit_price": 450.0,
          "total": 900.0
        },
        {
          "description": "Cold Storage & Automated Disaster Recovery",
          "quantity": 1.0,
          "unit_price": 600.0,
          "total": 600.0
        }
      ],
      "subtotal": 8000.0,
      "discount_amount": 400.0,
      "tax_amount": 627.0,
      "grand_total": 8227.0,
      "currency": "USD"
    },
    "telemetry": {
      "parse_time_ms": 18.4,
      "chunk_time_ms": 12.1,
      "embedding_time_ms": 54.3,
      "extraction_time_ms": 3396.0,
      "extraction_retries": 0,
      "total_time_ms": 3480.8
    }
  },
  "error": null
}
```

---

## 3. Hybrid RAG Search API

### `POST /api/v1/documents/search`
Executes multi-stage hybrid search across indexed document chunks using pgvector dense embeddings, PostgreSQL GIN sparse keyword search, Reciprocal Rank Fusion (RRF), and local neural Cross-Encoder reranking.

* **Method:** `POST`
* **Content-Type:** `application/json`
* **Response Status Codes:** `200 OK`, `400 Bad Request`, `404 Not Found`

#### Request JSON Schema
```json
{
  "query": "string (Required: Search query or prompt)",
  "mode": "string (Optional: 'hybrid' | 'vector' | 'keyword', Default: 'hybrid')",
  "tenant_id": "string (Optional: UUID to filter search boundary)",
  "document_id": "string (Optional: UUID to confine search to a single document)",
  "top_k": "integer (Optional: Number of chunks returned, Default: 5, Range: 1-50)",
  "rerank": "boolean (Optional: Run local FlashRank Cross-Encoder, Default: true)",
  "use_semantic_cache": "boolean (Optional: Check Redis semantic vector cache, Default: true)"
}
```

#### Production `curl` Example (Hybrid RRF + Neural Reranker)
```bash
curl -X POST "http://localhost:8000/api/v1/documents/search" \
     -H "X-Tenant-ID: a1b2c3d4-e5f6-7a8b-9c0d-1e2f3a4b5c6d" \
     -H "Content-Type: application/json" \
     -d '{
       "query": "What are the service credit terms for downtime exceeding 30 minutes?",
       "mode": "hybrid",
       "top_k": 3,
       "rerank": true,
       "use_semantic_cache": true
     }'
```

#### JSON Response Payload (`200 OK`)
```json
{
  "query": "What are the service credit terms for downtime exceeding 30 minutes?",
  "mode": "hybrid",
  "rerank_applied": true,
  "cache_hit": false,
  "total_candidates_retrieved": 8,
  "results": [
    {
      "chunk_id": "f1a2b3c4-d5e6-7a8b-9c0d-1e2f3a4b5c6d",
      "document_id": "e4f5a6b7-c8d9-0e1f-2a3b-4c5d6e7f8a9b",
      "filename": "enterprise_invoice.pdf",
      "page_number": 2,
      "chunk_index": 5,
      "content": "Clause 1: Service Level Agreement (SLA) & Uptime Guarantee. Apex Cloud Infrastructure guarantees 99.95% monthly uptime across all provisioned clusters. In the event of unscheduled service interruptions exceeding thirty (30) consecutive minutes, the Customer is entitled to a service credit equal to 10% of monthly recurring fees.",
      "vector_score": 0.8654,
      "keyword_score": 0.782,
      "rrf_score": 0.0328,
      "rerank_score": 0.9841,
      "final_rank": 1
    },
    {
      "chunk_id": "a2b3c4d5-e6f7-8a9b-0c1d-2e3f4a5b6c7d",
      "document_id": "e4f5a6b7-c8d9-0e1f-2a3b-4c5d6e7f8a9b",
      "filename": "enterprise_invoice.pdf",
      "page_number": 3,
      "chunk_index": 9,
      "content": "Clause 3: Remedies and Credit Claims. All service credit claims must be submitted in writing within fourteen (14) calendar days of the validated incident report. Credits are applied exclusively to subsequent billing cycles and are non-refundable in cash.",
      "vector_score": 0.791,
      "keyword_score": 0.654,
      "rrf_score": 0.0284,
      "rerank_score": 0.842,
      "final_rank": 2
    }
  ],
  "telemetry": {
    "dense_time_ms": 14.2,
    "sparse_time_ms": 8.1,
    "rrf_time_ms": 1.2,
    "rerank_time_ms": 19.1,
    "total_time_ms": 42.6
  }
}
```

#### Response Field Reference (`SearchResponse`)
| Field | Type | Description |
| :--- | :--- | :--- |
| `query` | `string` | Original search query string |
| `mode` | `string` | Retrieval mode executed (`hybrid`, `vector`, or `keyword`) |
| `rerank_applied` | `boolean` | `true` if FlashRank Cross-Encoder succeeded; `false` if disabled or fell back gracefully |
| `cache_hit` | `boolean` | `true` when served from Redis semantic cache (`>= 0.95` cosine similarity) |
| `total_candidates_retrieved` | `integer` | Number of candidate chunks evaluated before final `top_k` slicing |
| `results[].filename` | `string` | Source PDF filename |
| `results[].vector_score` | `number \| null` | Dense pgvector cosine similarity score `[0..1]` |
| `results[].keyword_score` | `number \| null` | PostgreSQL FTS `ts_rank_cd` score |
| `results[].rrf_score` | `number \| null` | Reciprocal Rank Fusion composite score (`k=60`) |
| `results[].rerank_score` | `number \| null` | Local FlashRank Cross-Encoder relevance score |
| `results[].final_rank` | `integer` | 1-indexed final ordinal rank |
| `telemetry.dense_time_ms` | `number` | Stage 1 pgvector HNSW query latency (ms) |
| `telemetry.sparse_time_ms` | `number` | Stage 2 PostgreSQL GIN FTS query latency (ms) |
| `telemetry.rrf_time_ms` | `number` | Stage 3 Reciprocal Rank Fusion latency (ms) |
| `telemetry.rerank_time_ms` | `number` | Stage 4 FlashRank Cross-Encoder latency (ms) |
| `telemetry.total_time_ms` | `number` | End-to-end search execution latency (ms) |

---

## 3.5 Grounded AI Q&A API (AI Query Understanding + Cited Synthesis)

### `POST /api/v1/documents/ask`
Answers natural-language questions strictly grounded in the indexed document(s) (digital PDFs, scanned PDFs, or camera/handwritten photos):
1. Checks the Redis semantic Q&A cache (`0` Groq tokens on hit).
2. Sends the raw question to Groq AI first to fix spelling/grammar mistakes and rewrite it into a clean search query (`rewritten_query`).
3. Runs Track B Hybrid RAG + FlashRank (filtering out `< 0.01` noise chunks) to retrieve the Top-K relevant passages.
4. Synthesizes a concise, `[Page X]`-cited plain-text answer strictly from those excerpts.

* **Method:** `POST`
* **Content-Type:** `application/json`
* **Response Status Codes:** `200 OK`, `422 Unprocessable Entity`, `500 Internal Server Error`

#### Production `curl` Example
```bash
curl -X POST "http://localhost:8000/api/v1/documents/ask" \
     -H "Content-Type: application/json" \
     -H "X-Tenant-ID: a1b2c3d4-e5f6-7a8b-9c0d-1e2f3a4b5c6d" \
     -d '{
       "question": "wht srvce crdit if srvr down 45 min??",
       "mode": "hybrid",
       "document_id": "e4f5a6b7-c8d9-0e1f-2a3b-4c5d6e7f8a9b",
       "top_k": 4,
       "rerank": true,
       "use_semantic_cache": true
     }'
```

#### JSON Response Payload (`200 OK`)
```json
{
  "question": "wht srvce crdit if srvr down 45 min??",
  "rewritten_query": "service credit for 45 minute server downtime",
  "answer": "The agreement provides a 10% service credit for any single unplanned outage exceeding 30 consecutive minutes, so a 45-minute outage qualifies upon written claim within 30 days [Page 2].",
  "grounded": true,
  "cache_hit": false,
  "model_used": "openai/gpt-oss-120b",
  "prompt_tokens": 450,
  "completion_tokens": 237,
  "generation_time_ms": 1507.34,
  "total_time_ms": 1542.1,
  "sources": [],
  "search_telemetry": {
    "dense_time_ms": 11.0,
    "sparse_time_ms": 4.0,
    "rrf_time_ms": 0.5,
    "rerank_time_ms": 19.0,
    "total_time_ms": 34.5
  }
}
```

---

## 4. Document Management & Administrative Endpoints

### `GET /api/v1/documents`
Lists all documents ingested under the authenticated `X-Tenant-ID`.

* **Query Parameters:** `skip` (default 0), `limit` (default 50, max 100)
* **Response Code:** `200 OK`

```bash
curl -X GET "http://localhost:8000/api/v1/documents?skip=0&limit=10" \
     -H "X-Tenant-ID: a1b2c3d4-e5f6-7a8b-9c0d-1e2f3a4b5c6d"
```

### `GET /api/v1/documents/{document_id}`
Retrieves complete document metadata, chunk count, and validated extraction record.

* **Response Codes:** `200 OK`, `404 Not Found`

```bash
curl -X GET "http://localhost:8000/api/v1/documents/e4f5a6b7-c8d9-0e1f-2a3b-4c5d6e7f8a9b" \
     -H "X-Tenant-ID: a1b2c3d4-e5f6-7a8b-9c0d-1e2f3a4b5c6d"
```

### `DELETE /api/v1/documents/{document_id}`
Executes a cascading GDPR deletion, purging the document metadata, all dense vector chunk rows, and relational extractions in a single atomic transaction.

* **Response Codes:** `204 No Content`, `404 Not Found`

```bash
curl -X DELETE "http://localhost:8000/api/v1/documents/e4f5a6b7-c8d9-0e1f-2a3b-4c5d6e7f8a9b" \
     -H "X-Tenant-ID: a1b2c3d4-e5f6-7a8b-9c0d-1e2f3a4b5c6d"
```

---

## 5. System Health & Observability API

### `GET /api/v1/health`
Probes active database readiness, vector extension version, and AI model configurations.

* **Response Code:** `200 OK` (Healthy), `503 Service Unavailable` (Degraded)

#### `curl` Example
```bash
curl -X GET "http://localhost:8000/api/v1/health"
```

#### JSON Response Payload
```json
{
  "status": "healthy",
  "environment": "production",
  "database": {
    "status": "connected",
    "pgvector_extension": "active",
    "pgvector_version": "0.8.7"
  },
  "providers": {
    "mode": "100% Free Tier ($0.00)",
    "extraction_provider": "groq",
    "extraction_model": "openai/gpt-oss-120b",
    "vision_provider": "gemini",
    "vision_model": "gemini-3.5-flash-lite",
    "embedding_provider": "fastembed",
    "embedding_model": "BAAI/bge-small-en-v1.5",
    "embedding_dimensions": 384,
    "rerank_provider": "flashrank",
    "rerank_model": "ms-marco-MiniLM-L-12-v2"
  }
}
```
