import { Injectable, computed, signal, inject } from '@angular/core';
import { ApiService } from './api.service';
import {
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

  setTenantId(id: string): void {
    this.activeTenantId.set(id);
    this.activeDocument.set(null);
    this.searchResults.set([]);
  }

  ingestFile(file: File): void {
    this.isIngesting.set(true);
    this.ingestProgress.set(10);
    this.ingestStep.set('Buffering to Redis RAM & queuing Celery task...');
    this.errorMessage.set(null);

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
    const intervalId = setInterval(() => {
      this.api.getTaskStatus(taskId).subscribe({
        next: (statusResp) => {
          if (statusResp.status === 'SUCCESS' && statusResp.result) {
            clearInterval(intervalId);
            this.activeDocument.set(statusResp.result);
            this.ingestProgress.set(100);
            this.ingestStep.set('Completed');
            this.isIngesting.set(false);
          } else if (statusResp.status === 'FAILURE') {
            clearInterval(intervalId);
            this.errorMessage.set(statusResp.error || 'Ingestion failed in background worker');
            this.isIngesting.set(false);
          } else if (statusResp.status === 'PROCESSING') {
            this.ingestProgress.set(statusResp.progress_percent ?? 50);
            this.ingestStep.set(statusResp.step ? `Executing ${statusResp.step}...` : 'Processing...');
          }
        },
        error: () => {
          clearInterval(intervalId);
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
}
