import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpHeaders } from '@angular/common/http';
import { Observable } from 'rxjs';
import {
  AskResponse,
  AsyncIngestResponse,
  SearchMode,
  SearchResponse,
  SystemHealth,
  TaskStatusResponse,
} from '../models/workbench.types';

@Injectable({
  providedIn: 'root',
})
export class ApiService {
  private http = inject(HttpClient);
  private baseUrl = 'http://localhost:8000/api/v1';

  private buildHeaders(tenantId?: string): HttpHeaders {
    let headers = new HttpHeaders();
    if (tenantId) {
      headers = headers.set('X-Tenant-ID', tenantId);
    }
    return headers;
  }

  /** Dispatches an asynchronous zero-disk PDF ingestion job (HTTP 202 Accepted). */
  startIngestion(file: File, tenantId?: string): Observable<AsyncIngestResponse> {
    const formData = new FormData();
    formData.append('file', file, file.name);
    return this.http.post<AsyncIngestResponse>(
      `${this.baseUrl}/documents/ingest`,
      formData,
      { headers: this.buildHeaders(tenantId) }
    );
  }

  /** Polls Celery task progress, step, and final extraction result. */
  getTaskStatus(taskId: string): Observable<TaskStatusResponse> {
    return this.http.get<TaskStatusResponse>(`${this.baseUrl}/documents/status/${taskId}`);
  }

  /** Executes Hybrid RAG search (Semantic Cache + Vector + Keyword + RRF + FlashRank Reranker). */
  searchDocuments(
    params: {
      query: string;
      mode: SearchMode;
      tenant_id?: string;
      document_id?: string;
      top_k?: number;
      rerank?: boolean;
      use_semantic_cache?: boolean;
    },
    tenantId?: string
  ): Observable<SearchResponse> {
    return this.http.post<SearchResponse>(`${this.baseUrl}/documents/search`, params, {
      headers: this.buildHeaders(tenantId),
    });
  }

  /** Asks a natural-language question grounded strictly in Top-K retrieved document chunks. */
  askDocument(
    params: {
      question: string;
      mode: SearchMode;
      tenant_id?: string;
      document_id?: string;
      top_k?: number;
      rerank?: boolean;
      use_semantic_cache?: boolean;
    },
    tenantId?: string
  ): Observable<AskResponse> {
    return this.http.post<AskResponse>(`${this.baseUrl}/documents/ask`, params, {
      headers: this.buildHeaders(tenantId),
    });
  }

  /** Probes backend health, pgvector readiness, and active AI model providers. */
  getHealth(): Observable<SystemHealth> {
    return this.http.get<SystemHealth>(`${this.baseUrl}/health`);
  }

  /** Lists all ingested documents for the active tenant. */
  listDocuments(tenantId?: string): Observable<unknown[]> {
    return this.http.get<unknown[]>(`${this.baseUrl}/documents`, {
      headers: this.buildHeaders(tenantId),
    });
  }
}
