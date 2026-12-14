import { Injectable, computed, signal, inject } from '@angular/core';
import { ApiService } from './api.service';
import {
  AskResponse,
  ChunkSearchResult,
  IngestResponse,
  SearchMode,
  SearchTelemetry,
  SystemHealth,
} from '../models/workbench.types';

@Injectable({
  providedIn: 'root',
})
export class WorkbenchStateService {
  private api = inject(ApiService);

  // Core Reactive Signals
  readonly activeTenantId = signal<string>('00000000-0000-0000-0000-000000000001');
  readonly activeDocument = signal<IngestResponse | null>(null);
  readonly searchResults = signal<ChunkSearchResult[]>([]);
  readonly searchTelemetry = signal<SearchTelemetry | null>(null);
  readonly lastSearchCacheHit = signal<boolean>(false);
  readonly askResponse = signal<AskResponse | null>(null);
  readonly isAsking = signal<boolean>(false);
  readonly activeSearchMode = signal<SearchMode>('hybrid');
  readonly isIngesting = signal<boolean>(false);
  readonly ingestProgress = signal<number>(0);
  readonly ingestStep = signal<string>('');
  readonly isSearching = signal<boolean>(false);
  readonly systemHealth = signal<SystemHealth | null>(null);
  readonly errorMessage = signal<string | null>(null);
  readonly topK = signal<number>(5);
  readonly rerankEnabled = signal<boolean>(true);
  readonly semanticCacheEnabled = signal<boolean>(true);
  private activePollTimer: ReturnType<typeof setInterval> | null = null;

  // Computed Derivations
  readonly hasDocument = computed(() => !!this.activeDocument());
  readonly validationPassed = computed(() => {
    const doc = this.activeDocument();
    if (!doc) return true;
    return doc.extraction_validation_passed ?? doc.validation_passed ?? true;
  });
  readonly extractionRetries = computed(
    () => this.activeDocument()?.telemetry?.extraction_retries ?? 0
  );
  readonly lineItems = computed(
    () => this.activeDocument()?.extraction?.line_items ?? []
  );
  readonly hasSearchResults = computed(() => this.searchResults().length > 0);
  readonly totalIngestLatency = computed(
    () => this.activeDocument()?.telemetry?.total_time_ms ?? 0
  );

  constructor() {
    this.refreshHealth();
  }

  refreshHealth(): void {
    this.api.getHealth().subscribe({
      next: (health) => this.systemHealth.set(health),
      error: (err) => console.warn('Health probe failed:', err),
    });
  }

  setSearchMode(mode: SearchMode): void {
    this.activeSearchMode.set(mode);
  }

  setTopK(k: number): void {
    this.topK.set(k);
  }

  toggleRerank(): void {
    this.rerankEnabled.update((v) => !v);
  }

  toggleSemanticCache(): void {
    this.semanticCacheEnabled.update((v) => !v);
  }

  private clearPollTimer(): void {
    if (this.activePollTimer !== null) {
      clearInterval(this.activePollTimer);
      this.activePollTimer = null;
    }
  }

  setTenantId(id: string): void {
    this.clearPollTimer();
    this.activeTenantId.set(id);
    this.activeDocument.set(null);
    this.searchResults.set([]);
    this.askResponse.set(null);
  }

  ingestFile(file: File): void {
    this.clearPollTimer();
    this.isIngesting.set(true);
    this.ingestProgress.set(10);
    this.ingestStep.set('Buffering to Redis RAM & queuing Celery task...');
    this.errorMessage.set(null);
    this.askResponse.set(null);

    this.api.startIngestion(file, this.activeTenantId()).subscribe({
      next: (asyncResp) => {
        this.ingestProgress.set(20);
        this.ingestStep.set('Task queued. Waiting for background worker...');
        this.pollTaskStatus(asyncResp.task_id);
      },
      error: (err) => {
        const errorDetail = err?.error?.detail || err?.message || 'Failed to dispatch ingestion';
        this.errorMessage.set(errorDetail);
        this.isIngesting.set(false);
      },
    });
  }

  private pollTaskStatus(taskId: string): void {
    this.clearPollTimer();
    const pollStartedAt = Date.now();
    const maxPollMs = 180_000;

    this.activePollTimer = setInterval(() => {
      if (Date.now() - pollStartedAt > maxPollMs) {
        this.clearPollTimer();
        this.errorMessage.set('Ingestion timed out waiting for background worker. Verify Celery is running.');
        this.isIngesting.set(false);
        return;
      }

      this.api.getTaskStatus(taskId).subscribe({
        next: (statusResp) => {
          if (statusResp.status === 'SUCCESS' && statusResp.result) {
            this.clearPollTimer();
            this.activeDocument.set(statusResp.result);
            this.ingestProgress.set(100);
            this.ingestStep.set('Completed');
            this.isIngesting.set(false);
          } else if (statusResp.status === 'FAILURE') {
            this.clearPollTimer();
            this.errorMessage.set(statusResp.error || 'Ingestion failed in background worker');
            this.isIngesting.set(false);
          } else if (statusResp.status === 'PROCESSING') {
            this.ingestProgress.set(statusResp.progress_percent ?? 50);
            this.ingestStep.set(statusResp.step ? `Executing ${statusResp.step}...` : 'Processing...');
          }
        },
        error: () => {
          this.clearPollTimer();
          this.errorMessage.set('Lost connection to task status monitor');
          this.isIngesting.set(false);
        },
      });
    }, 800);
  }

  executeSearch(query: string): void {
    if (!query.trim()) return;

    this.isSearching.set(true);
    this.errorMessage.set(null);
    this.askResponse.set(null);

    const docId = this.activeDocument()?.document_id;

    this.api
      .searchDocuments(
        {
          query: query.trim(),
          mode: this.activeSearchMode(),
          tenant_id: this.activeTenantId(),
          document_id: docId,
          top_k: this.topK(),
          rerank: this.rerankEnabled(),
          use_semantic_cache: this.semanticCacheEnabled(),
        },
        this.activeTenantId()
      )
      .subscribe({
        next: (resp) => {
          this.searchResults.set(resp.results);
          this.searchTelemetry.set(resp.telemetry);
          this.lastSearchCacheHit.set(!!resp.cache_hit);
          this.isSearching.set(false);
        },
        error: (err) => {
          const detail = err?.error?.detail || err?.message || 'Search execution failed';
          this.errorMessage.set(detail);
          this.isSearching.set(false);
        },
      });
  }

  askQuestion(question: string): void {
    if (!question.trim()) return;

    this.isAsking.set(true);
    this.errorMessage.set(null);

    const docId = this.activeDocument()?.document_id;

    this.api
      .askDocument(
        {
          question: question.trim(),
          mode: this.activeSearchMode(),
          tenant_id: this.activeTenantId(),
          document_id: docId,
          top_k: Math.min(this.topK(), 4),
          rerank: this.rerankEnabled(),
          use_semantic_cache: this.semanticCacheEnabled(),
        },
        this.activeTenantId()
      )
      .subscribe({
        next: (resp) => {
          this.askResponse.set(resp);
          this.searchResults.set(resp.sources);
          this.searchTelemetry.set(resp.search_telemetry);
          this.lastSearchCacheHit.set(resp.cache_hit);
          this.isAsking.set(false);
        },
        error: (err) => {
          const detail = err?.error?.detail || err?.message || 'AI Q&A execution failed';
          this.errorMessage.set(detail);
          this.isAsking.set(false);
        },
      });
  }
}
