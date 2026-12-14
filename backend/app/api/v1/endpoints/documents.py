import asyncio
import logging
import uuid
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID
from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.redis_client import get_redis_client
from app.database import get_db, set_session_tenant
from app.models.document import Document, DocumentChunk
from app.schemas.search import AskRequest, AskResponse, SearchRequest, SearchResponse
from app.schemas.telemetry import AsyncIngestResponse, TaskStatusResponse
from app.services.qa_service import qa_service
from app.services.rag_service import rag_service
from app.tasks.ingest_tasks import ingest_document_task

logger = logging.getLogger("docuvault.api.documents")
router = APIRouter(prefix="/documents", tags=["Documents & RAG"])

MAX_FILE_SIZE_BYTES = 30 * 1024 * 1024  # 30 MB RAM ceiling
CHUNK_STREAM_SIZE = 1024 * 1024  # 1 MB streaming window
SUPPORTED_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg", ".webp")
SUPPORTED_CONTENT_TYPES = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/webp",
}


def _buffer_upload_in_redis_sync(redis_key: str, file_bytes: bytes, ttl_seconds: int = 3600) -> None:
    """Writes raw PDF bytes to the shared pooled Redis client (executed off the event loop)."""
    client = get_redis_client(decode_responses=False)
    client.setex(redis_key, ttl_seconds, file_bytes)


def _read_celery_task_status_sync(
    task_id: str,
) -> Tuple[str, Optional[str], Optional[int], Optional[Dict[str, Any]], Optional[str]]:
    """Inspects Celery AsyncResult from Redis off the FastAPI event loop."""
    async_result = celery_app.AsyncResult(task_id)
    state = async_result.state
    step = None
    progress_percent = None
    result_data = None
    error_msg = None

    if state == "SUCCESS":
        result_data = async_result.result
        progress_percent = 100
        step = "completed"
    elif state == "FAILURE":
        error_msg = str(async_result.result)
    elif state == "PROCESSING":
        info = async_result.info or {}
        step = info.get("step")
        progress_percent = info.get("progress")
    elif state == "PENDING":
        progress_percent = 0
        step = "queued"

    return state, step, progress_percent, result_data, error_msg


@router.post(
    "/ingest",
    response_model=AsyncIngestResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Accept PDF in-memory, buffer to Redis RAM, and dispatch asynchronous Celery task.",
)
async def ingest_document(
    file: UploadFile = File(..., description="Multipart PDF document"),
    x_tenant_id: Optional[UUID] = Header(None, alias="X-Tenant-ID", description="Tenant UUID for isolation"),
) -> AsyncIngestResponse:
    """
    Asynchronous Zero-Disk Ingestion Pipeline:
    1. Streams file in 1 MB RAM chunks up to a 30 MB ceiling (HTTP 413 on overflow).
    2. Buffers raw bytes into volatile Redis RAM with a 1-hour auto-expiring TTL.
    3. Dispatches background Celery ingestion task (Track A + Track B).
    4. Returns HTTP 202 Accepted immediately with task_id for status polling.
    """
    tenant_id = x_tenant_id or UUID(settings.DEFAULT_TENANT_ID)

    default_ext = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
    }.get(file.content_type or "", ".pdf")
    filename = file.filename or f"untitled{default_ext}"
    if not filename.lower().endswith(SUPPORTED_EXTENSIONS) and file.content_type not in SUPPORTED_CONTENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid file format. Supported formats: PDF, PNG, JPG, JPEG, WEBP.",
        )

    byte_chunks: List[bytes] = []
    total_bytes_read = 0

    while True:
        chunk = await file.read(CHUNK_STREAM_SIZE)
        if not chunk:
            break
        total_bytes_read += len(chunk)
        if total_bytes_read > MAX_FILE_SIZE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Payload Too Large: PDF exceeds 30 MB RAM ceiling.",
            )
        byte_chunks.append(chunk)

    if total_bytes_read == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The uploaded PDF file is empty (0 bytes).",
        )

    file_bytes = b"".join(byte_chunks)
    task_id = str(uuid.uuid4())
    redis_key = f"upload:{task_id}"

    try:
        await asyncio.to_thread(_buffer_upload_in_redis_sync, redis_key, file_bytes, 3600)
    except Exception as exc:
        logger.error("Failed to buffer upload in Redis: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to buffer document for background processing.",
        )

    await asyncio.to_thread(
        ingest_document_task.apply_async,
        args=[task_id, str(tenant_id), filename],
        task_id=task_id,
    )

    logger.info("Dispatched async ingestion task %s for tenant %s (file: %s)", task_id, tenant_id, filename)

    return AsyncIngestResponse(
        task_id=task_id,
        tenant_id=tenant_id,
        filename=filename,
        file_size_bytes=total_bytes_read,
        status="ACCEPTED",
        message="Document accepted for asynchronous ingestion. Poll /api/v1/documents/status/{task_id} for progress.",
    )


@router.get(
    "/status/{task_id}",
    response_model=TaskStatusResponse,
    summary="Poll status, progress, and results of an asynchronous ingestion task.",
)
async def get_task_status(task_id: str) -> TaskStatusResponse:
    """
    Polling endpoint for Celery background tasks.
    Returns task state (PENDING, PROCESSING, SUCCESS, FAILURE), progress percentage, and final extraction.
    """
    state, step, progress_percent, result_data, error_msg = await asyncio.to_thread(
        _read_celery_task_status_sync, task_id
    )

    return TaskStatusResponse(
        task_id=task_id,
        status=state,
        step=step,
        progress_percent=progress_percent,
        result=result_data,
        error=error_msg,
    )


@router.post(
    "/search",
    response_model=SearchResponse,
    summary="Execute Hybrid RAG search (Semantic Caching + HNSW + GIN + RRF + FlashRank).",
)
async def search_documents(
    payload: SearchRequest,
    x_tenant_id: Optional[UUID] = Header(None, alias="X-Tenant-ID", description="Tenant UUID for isolation"),
    db: AsyncSession = Depends(get_db),
) -> SearchResponse:
    """
    Track B: Hybrid Search API with Redis Semantic Caching & Multi-Tenancy.
    Checks Redis semantic cache (>0.95 similarity), falls back to 4-stage cascade, and returns citations.
    """
    tenant_id = payload.tenant_id or x_tenant_id or UUID(settings.DEFAULT_TENANT_ID)

    return await rag_service.execute_search(
        db=db,
        query=payload.query,
        tenant_id=tenant_id,
        mode=payload.mode,
        document_id=payload.document_id,
        top_k=payload.top_k,
        rerank=payload.rerank,
        use_semantic_cache=payload.use_semantic_cache,
    )


@router.post(
    "/ask",
    response_model=AskResponse,
    summary="Ask a natural-language question answered strictly from retrieved cited document chunks.",
)
async def ask_document(
    payload: AskRequest,
    x_tenant_id: Optional[UUID] = Header(None, alias="X-Tenant-ID", description="Tenant UUID for isolation"),
    db: AsyncSession = Depends(get_db),
) -> AskResponse:
    """
    Grounded RAG Q&A (Track B Retrieval + Groq Generation):
    Retrieves Top-K cited passages via Hybrid RAG + FlashRank and synthesizes a
    concise, page-cited answer with Redis semantic caching.
    """
    tenant_id = payload.tenant_id or x_tenant_id or UUID(settings.DEFAULT_TENANT_ID)

    return await qa_service.ask_question(
        db=db,
        question=payload.question,
        tenant_id=tenant_id,
        mode=payload.mode,
        document_id=payload.document_id,
        top_k=payload.top_k,
        rerank=payload.rerank,
        use_semantic_cache=payload.use_semantic_cache,
    )


@router.get(
    "",
    summary="List all ingested documents for the active tenant.",
)
async def list_documents(
    skip: int = 0,
    limit: int = 50,
    x_tenant_id: Optional[UUID] = Header(None, alias="X-Tenant-ID", description="Tenant UUID for isolation"),
    db: AsyncSession = Depends(get_db),
):
    """Returns a list of all documents belonging to the authenticated tenant."""
    tenant_id = x_tenant_id or UUID(settings.DEFAULT_TENANT_ID)
    await set_session_tenant(db, tenant_id)

    stmt = (
        select(
            Document.id,
            Document.tenant_id,
            Document.filename,
            Document.file_size_bytes,
            Document.page_count,
            Document.status,
            Document.created_at,
            func.count(DocumentChunk.id).label("total_chunks"),
        )
        .outerjoin(DocumentChunk, Document.id == DocumentChunk.document_id)
        .where(Document.tenant_id == tenant_id)
        .group_by(Document.id)
        .order_by(Document.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    result = await db.execute(stmt)
    rows = result.fetchall()

    return [
        {
            "id": row.id,
            "tenant_id": row.tenant_id,
            "filename": row.filename,
            "file_size_bytes": row.file_size_bytes,
            "page_count": row.page_count,
            "status": row.status,
            "created_at": row.created_at,
            "total_chunks": row.total_chunks,
        }
        for row in rows
    ]


@router.get(
    "/{document_id}",
    summary="Get document details, chunks, and Pydantic extraction record.",
)
async def get_document_detail(
    document_id: UUID,
    x_tenant_id: Optional[UUID] = Header(None, alias="X-Tenant-ID", description="Tenant UUID for isolation"),
    db: AsyncSession = Depends(get_db),
):
    """Retrieves complete document metadata and extraction details strictly isolated by tenant_id."""
    tenant_id = x_tenant_id or UUID(settings.DEFAULT_TENANT_ID)
    await set_session_tenant(db, tenant_id)

    stmt = (
        select(Document)
        .where(Document.id == document_id, Document.tenant_id == tenant_id)
        .options(
            selectinload(Document.extractions),
            selectinload(Document.chunks),
        )
    )
    result = await db.execute(stmt)
    document = result.scalar_one_or_none()

    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found for this tenant.",
        )

    latest_extraction = document.extractions[0] if document.extractions else None

    return {
        "id": document.id,
        "tenant_id": document.tenant_id,
        "filename": document.filename,
        "file_size_bytes": document.file_size_bytes,
        "page_count": document.page_count,
        "created_at": document.created_at,
        "total_chunks": len(document.chunks),
        "extraction": latest_extraction.extracted_data if latest_extraction else None,
        "validation_passed": latest_extraction.validation_passed if latest_extraction else True,
        "extraction_validation_passed": latest_extraction.validation_passed if latest_extraction else True,
        "retry_count": latest_extraction.retry_count if latest_extraction else 0,
        "extraction_latency_ms": latest_extraction.latency_ms if latest_extraction else 0.0,
    }


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a document and cascade its chunks and extractions.",
)
async def delete_document(
    document_id: UUID,
    x_tenant_id: Optional[UUID] = Header(None, alias="X-Tenant-ID", description="Tenant UUID for isolation"),
    db: AsyncSession = Depends(get_db),
):
    """Permanently deletes a document and all related vector chunks isolated by tenant_id."""
    tenant_id = x_tenant_id or UUID(settings.DEFAULT_TENANT_ID)
    await set_session_tenant(db, tenant_id)

    stmt = delete(Document).where(Document.id == document_id, Document.tenant_id == tenant_id)
    result = await db.execute(stmt)
    if result.rowcount == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found for this tenant.",
        )
    await db.commit()
