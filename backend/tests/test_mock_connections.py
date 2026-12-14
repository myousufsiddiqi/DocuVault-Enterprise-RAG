import asyncio
import io
import uuid
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi.testclient import TestClient

from app.database import get_db, init_db_extensions, set_session_tenant
from app.main import app
from app.schemas.search import ChunkSearchResult, SearchMode, SearchResponse, SearchTelemetry
from app.services.qa_service import qa_service
from app.services.rag_service import is_lexically_meaningful, rag_service
from app.services.vision_service import vision_service


def test_mock_redis_buffering():
    """Validates Redis RAM buffering and ephemeral 1-hour TTL without a live Redis container."""
    mock_redis = MagicMock()
    mock_redis.setex.return_value = True
    mock_redis.get.return_value = b"%PDF-1.4 mock binary stream"
    mock_redis.delete.return_value = 1

    with patch("redis.from_url", return_value=mock_redis):
        import redis

        r = redis.from_url("redis://localhost:6379/0")
        task_id = str(uuid.uuid4())
        test_payload = b"%PDF-1.4 mock binary stream"

        r.setex(f"upload:{task_id}", 3600, test_payload)
        mock_redis.setex.assert_called_once_with(f"upload:{task_id}", 3600, test_payload)

        retrieved = r.get(f"upload:{task_id}")
        assert retrieved == test_payload

        r.delete(f"upload:{task_id}")
        mock_redis.delete.assert_called_once_with(f"upload:{task_id}")


def test_mock_postgres_session_and_tenant_isolation():
    """Validates multi-tenant transaction boundary using set_session_tenant with AsyncMock."""
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock()
    tenant_id = uuid.uuid4()

    asyncio.run(set_session_tenant(mock_session, tenant_id))
    mock_session.execute.assert_awaited_once()
    call_args = mock_session.execute.call_args
    assert call_args[0][1] == {"tenant_id": str(tenant_id)}


def test_health_check_endpoint_with_mocked_db():
    """Tests FastAPI /api/v1/health endpoint with dependency override for get_db."""
    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.fetchone.return_value = ("0.8.7",)
    mock_session.execute = AsyncMock(return_value=mock_result)

    async def override_get_db():
        yield mock_session

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        response = client.get("/api/v1/health")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["database"]["status"] == "connected"
    assert data["database"]["pgvector_extension"] == "active"


def test_async_ingest_dispatches_to_redis_and_celery():
    """Tests POST /api/v1/documents/ingest returns 202 Accepted using mocked pooled Redis and Celery."""
    mock_redis = MagicMock()
    mock_apply = MagicMock()
    tenant_uuid = str(uuid.uuid4())

    with (
        patch("app.api.v1.endpoints.documents.get_redis_client", return_value=mock_redis),
        patch("app.api.v1.endpoints.documents.ingest_document_task.apply_async", mock_apply),
    ):
        client = TestClient(app)
        pdf_stream = io.BytesIO(b"%PDF-1.4\n%Mock Enterprise Document\n%%EOF")
        response = client.post(
            "/api/v1/documents/ingest",
            headers={"X-Tenant-ID": tenant_uuid},
            files={"file": ("sample_invoice.pdf", pdf_stream, "application/pdf")},
        )

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "ACCEPTED"
    assert body["tenant_id"] == tenant_uuid
    assert body["filename"] == "sample_invoice.pdf"
    mock_redis.setex.assert_called_once()
    mock_apply.assert_called_once()


def test_task_status_endpoint_offloads_celery_lookup():
    """Tests GET /api/v1/documents/status/{task_id} using mocked Celery AsyncResult."""
    mock_async_result = MagicMock()
    mock_async_result.state = "PROCESSING"
    mock_async_result.info = {"step": "embedding", "progress": 70}

    with patch("app.api.v1.endpoints.documents.celery_app.AsyncResult", return_value=mock_async_result):
        client = TestClient(app)
        response = client.get("/api/v1/documents/status/test-task-123")

    assert response.status_code == 200
    body = response.json()
    assert body["task_id"] == "test-task-123"
    assert body["status"] == "PROCESSING"
    assert body["step"] == "embedding"
    assert body["progress_percent"] == 70


def test_stopword_only_query_skips_fts_and_rrf():
    """Verifies stopword-only queries bypass Stage 2 (FTS) and Stage 3 (RRF) and pass dense results cleanly."""
    assert is_lexically_meaningful("the and of to ???") is False
    assert is_lexically_meaningful("invoice total") is True

    doc_id = uuid.uuid4()
    chunk_1 = uuid.uuid4()
    chunk_2 = uuid.uuid4()

    row_1 = MagicMock()
    row_1._mapping = {
        "id": chunk_1,
        "document_id": doc_id,
        "filename": "invoice.pdf",
        "page_number": 1,
        "chunk_index": 0,
        "content": "Subtotal $8000.00",
        "vector_score": 0.91,
    }
    row_2 = MagicMock()
    row_2._mapping = {
        "id": chunk_2,
        "document_id": doc_id,
        "filename": "invoice.pdf",
        "page_number": 2,
        "chunk_index": 1,
        "content": "Grand Total $8227.00",
        "vector_score": 0.84,
    }

    dense_result = MagicMock()
    dense_result.fetchall.return_value = [row_1, row_2]

    mock_session = AsyncMock()
    # Call 1: set_config tenant context; Call 2: Stage 1 dense vector query (Stage 2 must NOT run)
    mock_session.execute = AsyncMock(side_effect=[MagicMock(), dense_result])

    with patch(
        "app.services.rag_service.embedding_service.generate_query_embedding",
        new=AsyncMock(return_value=[0.1] * 384),
    ):
        response = asyncio.run(
            rag_service.execute_search(
                db=mock_session,
                query="the and of to",
                mode=SearchMode.HYBRID,
                top_k=5,
                rerank=False,
                use_semantic_cache=False,
            )
        )

    assert mock_session.execute.await_count == 2
    assert response.telemetry.sparse_time_ms == 0.0
    assert response.telemetry.rrf_time_ms == 0.0
    assert len(response.results) == 2
    assert response.results[0].chunk_id == chunk_1
    assert response.results[0].vector_score == 0.91
    assert response.results[0].rrf_score is None
    assert response.results[0].keyword_score is None


def test_flashrank_exception_falls_back_gracefully():
    """Verifies FlashRank errors log a warning, set rerank_applied=False, and return pre-rerank order."""
    doc_id = uuid.uuid4()
    chunk_1 = uuid.uuid4()
    chunk_2 = uuid.uuid4()
    chunk_3 = uuid.uuid4()

    rows = []
    for idx, (cid, score) in enumerate([(chunk_1, 0.95), (chunk_2, 0.88), (chunk_3, 0.72)]):
        row = MagicMock()
        row._mapping = {
            "id": cid,
            "document_id": doc_id,
            "filename": "contract.pdf",
            "page_number": idx + 1,
            "chunk_index": idx,
            "content": f"Clause {idx + 1} content",
            "vector_score": score,
        }
        rows.append(row)

    dense_result = MagicMock()
    dense_result.fetchall.return_value = rows

    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(side_effect=[MagicMock(), dense_result])

    with (
        patch(
            "app.services.rag_service.embedding_service.generate_query_embedding",
            new=AsyncMock(return_value=[0.2] * 384),
        ),
        patch(
            "app.services.rag_service.reranker_service.rerank",
            new=AsyncMock(side_effect=RuntimeError("Simulated ONNX failure")),
        ),
    ):
        response = asyncio.run(
            rag_service.execute_search(
                db=mock_session,
                query="service credit terms",
                mode=SearchMode.VECTOR,
                top_k=2,
                rerank=True,
                use_semantic_cache=False,
            )
        )

    assert response.rerank_applied is False
    assert len(response.results) == 2
    assert [r.chunk_id for r in response.results] == [chunk_1, chunk_2]
    assert all(r.rerank_score is None for r in response.results)
    assert [r.final_rank for r in response.results] == [1, 2]


def test_image_upload_accepted_and_invalid_rejected():
    """Tests POST /api/v1/documents/ingest accepts handwritten PNG/JPG images and rejects unsupported files."""
    mock_redis = MagicMock()
    mock_apply = MagicMock()

    with (
        patch("app.api.v1.endpoints.documents.get_redis_client", return_value=mock_redis),
        patch("app.api.v1.endpoints.documents.ingest_document_task.apply_async", mock_apply),
    ):
        client = TestClient(app)
        img_resp = client.post(
            "/api/v1/documents/ingest",
            files={"file": ("handwritten_receipt.png", io.BytesIO(b"\x89PNG\r\n\x1a\nfake"), "image/png")},
        )
        bad_resp = client.post(
            "/api/v1/documents/ingest",
            files={"file": ("malware.exe", io.BytesIO(b"MZ"), "application/octet-stream")},
        )

    assert img_resp.status_code == 202
    assert img_resp.json()["filename"] == "handwritten_receipt.png"
    assert bad_resp.status_code == 400


def test_vision_service_transcribes_image_with_mocked_gemini():
    """Tests Gemini Vision OCR transcription and token accounting with mocked httpx client."""
    mock_http_response = MagicMock()
    mock_http_response.status_code = 200
    mock_http_response.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "INV-99 Total $120.00"}]}}],
        "usageMetadata": {"promptTokenCount": 512, "candidatesTokenCount": 14},
    }

    mock_client_instance = AsyncMock()
    mock_client_instance.post = AsyncMock(return_value=mock_http_response)
    mock_client_cm = AsyncMock()
    mock_client_cm.__aenter__.return_value = mock_client_instance

    with (
        patch("app.services.vision_service.settings.GEMINI_API_KEY", "test_gemini_key"),
        patch("app.services.vision_service.httpx.AsyncClient", return_value=mock_client_cm),
    ):
        text, p_tok, c_tok = asyncio.run(vision_service.transcribe_image(b"fake_png_bytes", "image/png"))

    assert text == "INV-99 Total $120.00"
    assert p_tok == 512
    assert c_tok == 14


def test_ask_endpoint_returns_grounded_answer_with_mocked_rag_and_groq():
    """Tests POST /api/v1/documents/ask rewrites a typo-ridden question via AI BEFORE RAG retrieval and returns a cited answer."""
    doc_id = uuid.uuid4()
    chunk_id = uuid.uuid4()
    rewritten = "What service credit applies for a 45 minute outage?"

    mock_search_response = SearchResponse(
        query=rewritten,
        mode=SearchMode.HYBRID,
        total_candidates_retrieved=1,
        rerank_applied=True,
        cache_hit=False,
        telemetry=SearchTelemetry(
            dense_time_ms=12.4,
            sparse_time_ms=4.1,
            rrf_time_ms=0.8,
            rerank_time_ms=18.2,
            total_time_ms=35.5,
        ),
        results=[
            ChunkSearchResult(
                chunk_id=chunk_id,
                document_id=doc_id,
                filename="enterprise_msa.pdf",
                page_number=2,
                chunk_index=3,
                content="Clause 1 SLA: Unplanned outages exceeding 30 minutes entitle the Client to a 10% service credit upon written notice within 30 days.",
                vector_score=0.92,
                keyword_score=0.71,
                rrf_score=0.032,
                rerank_score=0.98,
                final_rank=1,
            )
        ],
    )

    mock_rewrite_completion = MagicMock()
    mock_rewrite_completion.choices = [MagicMock(message=MagicMock(content=rewritten))]
    mock_rewrite_completion.usage = MagicMock(prompt_tokens=62, completion_tokens=11)

    mock_answer_completion = MagicMock()
    mock_answer_completion.choices = [
        MagicMock(message=MagicMock(content="A 10% service credit applies for unplanned outages exceeding 30 minutes, provided written notice is submitted within 30 days [Page 2]."))
    ]
    mock_answer_completion.usage = MagicMock(prompt_tokens=184, completion_tokens=31)

    mock_groq_client = MagicMock()
    mock_groq_client.chat.completions.create = AsyncMock(
        side_effect=[mock_rewrite_completion, mock_answer_completion]
    )
    mock_search = AsyncMock(return_value=mock_search_response)
    mock_session = AsyncMock()

    async def override_get_db():
        yield mock_session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with (
            patch("app.services.qa_service.rag_service.execute_search", new=mock_search),
            patch("app.services.qa_service.qa_service._get_client", return_value=mock_groq_client),
        ):
            client = TestClient(app)
            response = client.post(
                "/api/v1/documents/ask",
                json={
                    "question": "wht srvce crdit if outge 45 min??",
                    "mode": "hybrid",
                    "top_k": 4,
                    "rerank": True,
                    "use_semantic_cache": False,
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["grounded"] is True
    assert body["cache_hit"] is False
    assert body["rewritten_query"] == rewritten
    assert "[Page 2]" in body["answer"]
    assert body["prompt_tokens"] == 246
    assert body["completion_tokens"] == 42
    assert len(body["sources"]) == 1
    assert body["sources"][0]["page_number"] == 2
    # Verify Track B search received the AI-rewritten query, not the raw typo-heavy query
    assert mock_search.await_args.kwargs["query"] == rewritten
    assert mock_groq_client.chat.completions.create.await_count == 2


def test_ask_service_skips_answer_synthesis_when_no_chunks_found():
    """Verifies QAService runs query rewrite but skips answer synthesis when Track B retrieval finds no matching chunks."""
    empty_search = SearchResponse(
        query="What is the Martian tax rate?",
        mode=SearchMode.HYBRID,
        total_candidates_retrieved=0,
        rerank_applied=False,
        cache_hit=False,
        telemetry=SearchTelemetry(total_time_ms=8.1),
        results=[],
    )

    mock_rewrite_completion = MagicMock()
    mock_rewrite_completion.choices = [MagicMock(message=MagicMock(content="What is the Martian tax rate?"))]
    mock_rewrite_completion.usage = MagicMock(prompt_tokens=55, completion_tokens=8)

    mock_groq_client = MagicMock()
    mock_groq_client.chat.completions.create = AsyncMock(return_value=mock_rewrite_completion)
    mock_session = AsyncMock()

    with (
        patch("app.services.qa_service.rag_service.execute_search", new=AsyncMock(return_value=empty_search)),
        patch("app.services.qa_service.qa_service._get_client", return_value=mock_groq_client),
    ):
        result = asyncio.run(
            qa_service.ask_question(
                db=mock_session,
                question="wht is martian tx rte",
                use_semantic_cache=False,
            )
        )

    assert result.grounded is False
    assert result.rewritten_query == "What is the Martian tax rate?"
    assert result.prompt_tokens == 55
    assert result.completion_tokens == 8
    assert result.sources == []
    # Only the query-understanding call ran; answer synthesis was skipped
    assert mock_groq_client.chat.completions.create.await_count == 1


def test_flashrank_filters_near_zero_noise_chunks():
    """Verifies Stage 4 drops irrelevant Rerank < 0.01 filler chunks while keeping relevant hits."""
    doc_id = uuid.uuid4()
    chunk_1, chunk_2, chunk_3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    rows = []
    for idx, cid in enumerate([chunk_1, chunk_2, chunk_3]):
        row = MagicMock()
        row._mapping = {
            "id": cid,
            "document_id": doc_id,
            "filename": "contract.pdf",
            "page_number": idx + 1,
            "chunk_index": idx,
            "content": f"Clause {idx + 1} content",
            "vector_score": 0.9 - idx * 0.1,
        }
        rows.append(row)

    dense_result = MagicMock()
    dense_result.fetchall.return_value = rows
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(side_effect=[MagicMock(), dense_result])

    reranked = [
        {"meta": dict(rows[0]._mapping), "score": 0.87},
        {"meta": dict(rows[1]._mapping), "score": 0.0002},
        {"meta": dict(rows[2]._mapping), "score": 0.0},
    ]

    with (
        patch("app.services.rag_service.embedding_service.generate_query_embedding", new=AsyncMock(return_value=[0.1] * 384)),
        patch("app.services.rag_service.reranker_service.rerank", new=AsyncMock(return_value=reranked)),
    ):
        resp = asyncio.run(
            rag_service.execute_search(
                db=mock_session,
                query="service credit",
                mode=SearchMode.VECTOR,
                top_k=5,
                rerank=True,
                use_semantic_cache=False,
            )
        )

    assert resp.rerank_applied is True
    assert len(resp.results) == 1
    assert resp.results[0].chunk_id == chunk_1
    assert resp.results[0].rerank_score == 0.87


def test_init_db_extensions_applies_rls_policies():
    """Verifies startup DB initialization enables pgvector and applies RLS policies to all 3 tenant tables."""
    executed_sql = []

    async def fake_execute(stmt, *args, **kwargs):
        executed_sql.append(str(stmt))
        res = MagicMock()
        res.fetchone.return_value = ("vector", "0.8.7")
        return res

    mock_conn = AsyncMock()
    mock_conn.execute = AsyncMock(side_effect=fake_execute)
    mock_conn.run_sync = AsyncMock()

    mock_begin_cm = AsyncMock()
    mock_begin_cm.__aenter__.return_value = mock_conn
    mock_engine = MagicMock()
    mock_engine.begin.return_value = mock_begin_cm

    with patch("app.database.engine", mock_engine):
        asyncio.run(init_db_extensions())

    combined = "\n".join(executed_sql)
    assert "CREATE EXTENSION IF NOT EXISTS vector" in combined
    for table in ("documents", "document_chunks", "document_extractions"):
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in combined
        assert f"CREATE POLICY tenant_isolation_{table}" in combined


if __name__ == "__main__":
    test_mock_redis_buffering()
    test_mock_postgres_session_and_tenant_isolation()
    test_health_check_endpoint_with_mocked_db()
    test_async_ingest_dispatches_to_redis_and_celery()
    test_task_status_endpoint_offloads_celery_lookup()
    test_stopword_only_query_skips_fts_and_rrf()
    test_flashrank_exception_falls_back_gracefully()
    test_image_upload_accepted_and_invalid_rejected()
    test_vision_service_transcribes_image_with_mocked_gemini()
    test_ask_endpoint_returns_grounded_answer_with_mocked_rag_and_groq()
    test_ask_service_skips_answer_synthesis_when_no_chunks_found()
    test_flashrank_filters_near_zero_noise_chunks()
    test_init_db_extensions_applies_rls_policies()
    print("--- All Mock Connection, RAG Guard, Vision, Grounded Q&A & RLS Tests Passed ---")
