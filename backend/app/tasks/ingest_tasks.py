import asyncio
import logging
import time
from typing import Optional, Tuple
from uuid import UUID
from sqlalchemy import select

from app.core.celery_app import celery_app
from app.core.redis_client import get_redis_client
from app.database import AsyncSessionLocal, set_session_tenant
from app.models.document import Document, DocumentChunk, DocumentExtraction
from app.schemas.extraction import InvoiceExtractionSchema
from app.services.chunking_service import chunking_service
from app.services.embedding_service import embedding_service
from app.services.extractor_service import extractor_service
from app.services.pdf_service import pdf_service

logger = logging.getLogger("docuvault.tasks.ingest")


async def _find_cached_extraction(
    tenant_uuid: UUID, content_hash: str
) -> Optional[Tuple[InvoiceExtractionSchema, bool]]:
    """
    Checks PostgreSQL for an already-extracted record with the exact same
    (tenant_id, SHA-256 content_hash) so re-uploading identical PDFs consumes 0 LLM tokens.
    """
    async with AsyncSessionLocal() as session:
        await set_session_tenant(session, tenant_uuid)
        stmt = (
            select(DocumentExtraction)
            .join(Document, DocumentExtraction.document_id == Document.id)
            .where(Document.tenant_id == tenant_uuid, Document.content_hash == content_hash)
            .order_by(DocumentExtraction.created_at.desc())
            .limit(1)
        )
        result = await session.execute(stmt)
        existing = result.scalar_one_or_none()
        if existing and existing.extracted_data:
            return InvoiceExtractionSchema(**existing.extracted_data), bool(existing.validation_passed)
    return None


async def _async_ingest_pipeline(
    task_instance,
    task_id: str,
    tenant_id_str: str,
    filename: str,
    file_bytes: bytes,
) -> dict:
    total_start = time.perf_counter()
    tenant_uuid = UUID(tenant_id_str)
    file_size_bytes = len(file_bytes)

    # 1. In-memory parsing with PyMuPDF (zero disk I/O)
    task_instance.update_state(
        state="PROCESSING",
        meta={"step": "parsing", "progress": 15, "filename": filename},
    )
    parse_start = time.perf_counter()
    full_text, pages_data, page_count, content_hash = await pdf_service.extract_pdf_in_memory(file_bytes)
    parse_time_ms = round((time.perf_counter() - parse_start) * 1000.0, 2)

    if not full_text.strip():
        full_text = f"Scanned or empty document: {filename}"

    # 2. Track A: Structured Extraction (SHA-256 zero-token reuse OR single-pass Groq extraction)
    task_instance.update_state(
        state="PROCESSING",
        meta={"step": "extracting", "progress": 40, "filename": filename},
    )
    cached_hit = await _find_cached_extraction(tenant_uuid, content_hash)
    if cached_hit is not None:
        extraction, validation_passed = cached_hit
        retries_used = 0
        extract_ms = 0.0
        prompt_tokens = 0
        completion_tokens = 0
        logger.info("Reused existing SHA-256 extraction for '%s' (0 Groq tokens spent).", filename)
    else:
        (
            extraction,
            retries_used,
            extract_ms,
            validation_passed,
            prompt_tokens,
            completion_tokens,
        ) = await extractor_service.extract_with_telemetry(full_text)
    extraction_time_ms = round(extract_ms, 2)

    # 3. Track B: Chunking & Local FastEmbed Embeddings (384d)
    task_instance.update_state(
        state="PROCESSING",
        meta={"step": "embedding", "progress": 70, "filename": filename},
    )
    chunk_start = time.perf_counter()
    raw_chunks = await chunking_service.split_document_pages(pages_data)
    chunk_time_ms = round((time.perf_counter() - chunk_start) * 1000.0, 2)

    embed_start = time.perf_counter()
    chunk_texts = [c["content"] for c in raw_chunks]
    embeddings = await embedding_service.generate_embeddings(chunk_texts)
    embedding_time_ms = round((time.perf_counter() - embed_start) * 1000.0, 2)

    # 4. Atomic PostgreSQL Persistence with tenant_id isolation
    task_instance.update_state(
        state="PROCESSING",
        meta={"step": "persisting", "progress": 90, "filename": filename},
    )
    async with AsyncSessionLocal() as session:
        await set_session_tenant(session, tenant_uuid)

        db_document = Document(
            tenant_id=tenant_uuid,
            filename=filename,
            file_size_bytes=file_size_bytes,
            page_count=page_count,
            content_hash=content_hash,
            status="processed",
        )
        session.add(db_document)
        await session.flush()

        db_chunks = []
        for idx, chunk_data in enumerate(raw_chunks):
            embedding_vector = embeddings[idx] if idx < len(embeddings) else None
            db_chunks.append(
                DocumentChunk(
                    tenant_id=tenant_uuid,
                    document_id=db_document.id,
                    chunk_index=chunk_data["chunk_index"],
                    page_number=chunk_data["page_number"],
                    content=chunk_data["content"],
                    token_count=chunk_data["token_count"],
                    embedding=embedding_vector,
                )
            )

        session.add_all(db_chunks)

        extraction_dict = extraction.model_dump()
        db_extraction = DocumentExtraction(
            tenant_id=tenant_uuid,
            document_id=db_document.id,
            schema_type="invoice",
            extracted_data=extraction_dict,
            validation_passed=validation_passed,
            retry_count=retries_used,
            latency_ms=extract_ms,
        )
        session.add(db_extraction)

        await session.commit()
        await session.refresh(db_document)

        document_id_str = str(db_document.id)

    total_time_ms = round((time.perf_counter() - total_start) * 1000.0, 2)

    return {
        "status": "COMPLETED",
        "task_id": task_id,
        "tenant_id": tenant_id_str,
        "document_id": document_id_str,
        "filename": filename,
        "file_size_bytes": file_size_bytes,
        "page_count": page_count,
        "total_chunks": len(raw_chunks),
        "extraction": extraction_dict,
        "validation_passed": validation_passed,
        "extraction_validation_passed": validation_passed,
        "telemetry": {
            "parse_time_ms": parse_time_ms,
            "chunk_time_ms": chunk_time_ms,
            "embedding_time_ms": embedding_time_ms,
            "extraction_time_ms": extraction_time_ms,
            "extraction_retries": retries_used,
            "total_time_ms": total_time_ms,
            "estimated_prompt_tokens": prompt_tokens,
            "estimated_completion_tokens": completion_tokens,
            "cost_usd": 0.0,
        },
    }


@celery_app.task(bind=True, name="tasks.ingest_document_task")
def ingest_document_task(self, task_id: str, tenant_id: str, filename: str) -> dict:
    """
    Celery background worker task for asynchronous in-memory document ingestion.
    Fetches raw bytes from Redis RAM buffer, executes pipeline, and immediately evicts payload.
    """
    logger.info("Executing Celery ingestion task %s for tenant %s (file: %s)", task_id, tenant_id, filename)

    r = get_redis_client(decode_responses=False)
    redis_key = f"upload:{task_id}"
    file_bytes = r.get(redis_key)

    if not file_bytes:
        err_msg = f"Uploaded byte payload expired or not found in Redis for task {task_id}"
        logger.error(err_msg)
        raise ValueError(err_msg)

    try:
        result = asyncio.run(
            _async_ingest_pipeline(
                task_instance=self,
                task_id=task_id,
                tenant_id_str=tenant_id,
                filename=filename,
                file_bytes=file_bytes,
            )
        )
        logger.info("Celery task %s completed successfully for document %s", task_id, result.get("document_id"))
        return result
    finally:
        # Delete temporary byte buffer from Redis RAM immediately upon exit
        r.delete(redis_key)
