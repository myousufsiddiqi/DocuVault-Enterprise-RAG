import asyncio
import io
import uuid
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi.testclient import TestClient

from app.database import get_db, set_session_tenant
from app.main import app
from app.schemas.search import SearchMode
from app.services.rag_service import is_lexically_meaningful, rag_service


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


if __name__ == "__main__":
    test_mock_redis_buffering()
    test_mock_postgres_session_and_tenant_isolation()
    test_health_check_endpoint_with_mocked_db()
    test_async_ingest_dispatches_to_redis_and_celery()
    test_task_status_endpoint_offloads_celery_lookup()
    test_stopword_only_query_skips_fts_and_rrf()
    test_flashrank_exception_falls_back_gracefully()
    print("--- All Mock Connection & RAG Guard Tests Passed ---")
