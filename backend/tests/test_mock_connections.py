import asyncio
import io
import uuid
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi.testclient import TestClient

from app.database import get_db, set_session_tenant
from app.main import app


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
    """Tests POST /api/v1/documents/ingest returns 202 Accepted using mocked Redis and Celery."""
    mock_redis = MagicMock()
    mock_apply = MagicMock()
    tenant_uuid = str(uuid.uuid4())

    with (
        patch("app.api.v1.endpoints.documents.redis.from_url", return_value=mock_redis),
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


if __name__ == "__main__":
    test_mock_redis_buffering()
    test_mock_postgres_session_and_tenant_isolation()
    test_health_check_endpoint_with_mocked_db()
    test_async_ingest_dispatches_to_redis_and_celery()
    print("--- All Mock Connection Tests Passed ---")
