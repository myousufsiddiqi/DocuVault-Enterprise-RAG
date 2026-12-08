from typing import Any, Dict, Optional
from uuid import UUID
from pydantic import BaseModel

from app.schemas.extraction import InvoiceExtractionSchema


class IngestTelemetry(BaseModel):
    """Execution telemetry for document ingestion."""

    parse_time_ms: float = 0.0
    chunk_time_ms: float = 0.0
    embedding_time_ms: float = 0.0
    extraction_time_ms: float = 0.0
    extraction_retries: int = 0
    total_time_ms: float = 0.0
    estimated_prompt_tokens: int = 0
    estimated_completion_tokens: int = 0
    cost_usd: float = 0.0  # $0.00 in 100% free mode


class IngestResponse(BaseModel):
    """Completed ingestion result payload."""

    document_id: UUID
    tenant_id: Optional[UUID] = None
    filename: str
    file_size_bytes: int
    page_count: int
    total_chunks: int
    extraction: Optional[InvoiceExtractionSchema] = None
    validation_passed: bool = True
    extraction_validation_passed: bool = True
    telemetry: IngestTelemetry


class AsyncIngestResponse(BaseModel):
    """Immediate HTTP 202 Accepted payload returned by POST /api/v1/documents/ingest."""

    task_id: str
    tenant_id: UUID
    filename: str
    file_size_bytes: int
    status: str = "ACCEPTED"
    message: str


class TaskStatusResponse(BaseModel):
    """Polling payload returned by GET /api/v1/documents/status/{task_id}."""

    task_id: str
    status: str
    step: Optional[str] = None
    progress_percent: Optional[int] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
