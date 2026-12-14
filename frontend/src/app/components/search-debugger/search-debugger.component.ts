import { Component, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { WorkbenchStateService } from '../../services/workbench-state.service';

@Component({
  selector: 'app-search-debugger',
  standalone: true,
  imports: [CommonModule, FormsModule],
  template: `
    <div class="bg-gradient-to-b from-pine-800/95 to-pine-850/95 border border-pine-700/85 rounded-xl p-5 shadow-md shadow-black/20 mt-5">
      <!-- Header & Mode Selector -->
      <div class="flex flex-wrap items-center justify-between gap-3 mb-4">
        <div>
          <h2 class="text-sm font-semibold text-mist-100 uppercase tracking-wider flex items-center gap-2">
            <svg class="w-4 h-4 text-seafoam-300" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
            </svg>
            Hybrid RAG Q&amp;A &amp; Search Debugger
          </h2>
          <p class="text-xs text-mist-300">Ask grounded AI questions with citations or compare Vector, FTS &amp; RRF ranking</p>
        </div>

        <!-- Mode Toggles -->
        <div class="inline-flex rounded-lg bg-pine-950/90 p-1 border border-pine-700 text-xs font-medium">
          <button
            type="button"
            (click)="state.setSearchMode('hybrid')"
            [class.bg-clay-600]="state.activeSearchMode() === 'hybrid'"
            [class.text-mist-100]="state.activeSearchMode() === 'hybrid'"
            [class.shadow-sm]="state.activeSearchMode() === 'hybrid'"
            [class.text-mist-400]="state.activeSearchMode() !== 'hybrid'"
            class="px-3 py-1 rounded-md transition-all duration-150"
          >
            Hybrid (RRF)
          </button>
          <button
            type="button"
            (click)="state.setSearchMode('vector')"
            [class.bg-clay-600]="state.activeSearchMode() === 'vector'"
            [class.text-mist-100]="state.activeSearchMode() === 'vector'"
            [class.shadow-sm]="state.activeSearchMode() === 'vector'"
            [class.text-mist-400]="state.activeSearchMode() !== 'vector'"
            class="px-3 py-1 rounded-md transition-all duration-150"
          >
            Dense Vector
          </button>
          <button
            type="button"
            (click)="state.setSearchMode('keyword')"
            [class.bg-clay-600]="state.activeSearchMode() === 'keyword'"
            [class.text-mist-100]="state.activeSearchMode() === 'keyword'"
            [class.shadow-sm]="state.activeSearchMode() === 'keyword'"
            [class.text-mist-400]="state.activeSearchMode() !== 'keyword'"
            class="px-3 py-1 rounded-md transition-all duration-150"
          >
            Sparse Keyword
          </button>
        </div>
      </div>

      <!-- Search / Ask Input Bar -->
      <div class="flex gap-2 mb-3">
        <div class="relative flex-1">
          <input
            type="text"
            [(ngModel)]="searchQuery"
            (keyup.enter)="onAsk()"
            placeholder="Ask any question about the uploaded PDF or image..."
            class="w-full bg-pine-950/75 border border-pine-700 rounded-lg px-4 py-2.5 text-sm text-mist-100 placeholder-mist-400/80 focus:outline-none focus:border-sand-500 transition-colors"
          />
        </div>
        <button
          type="button"
          (click)="onAsk()"
          [disabled]="state.isAsking() || state.isSearching()"
          class="bg-seafoam-600 hover:bg-seafoam-500 disabled:opacity-50 text-mist-100 text-sm font-semibold px-4 py-2.5 rounded-lg shadow-sm transition-colors flex items-center gap-2 whitespace-nowrap"
        >
          @if (state.isAsking()) {
            <span class="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin"></span>
            Analyzing...
          } @else {
            Ask AI
          }
        </button>
        <button
          type="button"
          (click)="onSearch()"
          [disabled]="state.isSearching() || state.isAsking()"
          class="bg-clay-600 hover:bg-clay-500 disabled:opacity-50 text-mist-100 text-sm font-semibold px-4 py-2.5 rounded-lg shadow-sm transition-colors flex items-center gap-2 whitespace-nowrap"
        >
          @if (state.isSearching()) {
            <span class="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin"></span>
            Searching...
          } @else {
            Search
          }
        </button>
      </div>

      <!-- Retrieval Pipeline Controls -->
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-mist-300 border-t border-pine-700/80 pt-3 mb-4">
        <div class="flex items-center gap-4">
          <label class="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              [checked]="state.rerankEnabled()"
              (change)="state.toggleRerank()"
              class="rounded bg-pine-950 border-pine-600 text-sand-500 focus:ring-0 focus:ring-offset-0"
            />
            <span class="text-mist-200">Local FlashRank Cross-Encoder</span>
          </label>
          <label class="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              [checked]="state.semanticCacheEnabled()"
              (change)="state.toggleSemanticCache()"
              class="rounded bg-pine-950 border-pine-600 text-seafoam-500 focus:ring-0 focus:ring-offset-0"
            />
            <span class="text-mist-200">Redis Semantic Cache</span>
          </label>
        </div>

        @if (state.searchTelemetry(); as tel) {
          <div class="flex items-center gap-2 font-mono text-[11px] text-mist-300">
            @if (state.lastSearchCacheHit()) {
              <span class="px-2 py-0.5 rounded bg-seafoam-900/90 border border-seafoam-600/60 text-seafoam-300 font-semibold">
                CACHE HIT ({{ tel.total_time_ms.toFixed(1) }}ms)
              </span>
            } @else {
              <span>Dense: <b class="text-mist-100">{{ tel.dense_time_ms.toFixed(1) }}ms</b></span>
              <span>•</span>
              <span>Sparse: <b class="text-mist-100">{{ tel.sparse_time_ms.toFixed(1) }}ms</b></span>
              <span>•</span>
              <span>RRF: <b class="text-mist-100">{{ tel.rrf_time_ms.toFixed(1) }}ms</b></span>
              <span>•</span>
              <span>Rerank: <b class="text-mist-100">{{ tel.rerank_time_ms.toFixed(1) }}ms</b></span>
            }
          </div>
        }
      </div>

      <!-- Grounded AI Answer Card -->
      @if (state.askResponse(); as qa) {
        <div class="mb-4 p-4 rounded-xl bg-gradient-to-br from-seafoam-900/90 via-pine-900/90 to-pine-950/90 border border-seafoam-600/60 space-y-2.5">
          <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span class="font-semibold text-seafoam-300 uppercase tracking-wider flex items-center gap-1.5">
              <span class="w-2 h-2 rounded-full bg-seafoam-500"></span>
              Grounded AI Answer
            </span>
            <div class="flex items-center gap-2 font-mono text-[11px] text-mist-300">
              @if (qa.cache_hit) {
                <span class="px-2 py-0.5 rounded bg-pine-950/75 border border-seafoam-600/60 text-seafoam-300 font-semibold">
                  0 TOKENS (CACHE HIT)
                </span>
              } @else {
                <span class="px-2 py-0.5 rounded bg-pine-950/75 border border-pine-700 text-mist-200">
                  {{ qa.prompt_tokens }} in / {{ qa.completion_tokens }} out
                </span>
              }
              <span class="px-2 py-0.5 rounded bg-pine-950/75 border border-sand-600/50 text-sand-300">
                {{ qa.total_time_ms.toFixed(0) }} ms
              </span>
            </div>
          </div>
          @if (qa.rewritten_query && qa.rewritten_query.toLowerCase() !== qa.question.trim().toLowerCase()) {
            <div class="text-[11px] text-mist-200 bg-pine-950/65 border border-sand-600/45 rounded-lg px-2.5 py-1.5 font-mono">
              <span class="text-sand-300 font-semibold">AI Understood:</span> {{ qa.rewritten_query }}
            </div>
          }
          <p class="text-sm text-mist-100 leading-relaxed whitespace-pre-line">
            {{ qa.answer }}
          </p>
        </div>
      }

      <!-- Collapsible Supporting Sources Toggle (in Ask AI mode) -->
      @if (state.askResponse() && state.searchResults().length > 0) {
        <div class="mb-3 flex items-center justify-between">
          <button
            type="button"
            (click)="toggleSources()"
            class="inline-flex items-center gap-1.5 text-xs font-medium text-sand-300 hover:text-mist-100 bg-pine-950/75 hover:bg-pine-800 border border-pine-700 rounded-lg px-3 py-1.5 transition-colors"
          >
            <svg
              class="w-3.5 h-3.5 transition-transform duration-150"
              [class.rotate-90]="sourcesExpanded()"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7" />
            </svg>
            @if (sourcesExpanded()) {
              Hide {{ state.searchResults().length }} Supporting Source{{ state.searchResults().length === 1 ? '' : 's' }}
            } @else {
              Show {{ state.searchResults().length }} Supporting Source{{ state.searchResults().length === 1 ? '' : 's' }}
            }
          </button>
          <span class="text-[11px] text-mist-400">Retrieved verbatim passages used for grounding</span>
        </div>
      }

      <!-- Ranked Results Cards -->
      @if (!state.askResponse() || sourcesExpanded()) {
        <div class="space-y-3 max-h-[520px] overflow-y-auto pr-1">
          @if (state.searchResults().length === 0 && !state.isSearching() && !state.isAsking()) {
            <div class="text-center py-10 border border-dashed border-pine-600/80 rounded-lg text-mist-300 text-xs bg-pine-950/40">
              No results yet. Ingest a PDF or image, then click <b class="text-seafoam-300">Ask AI</b> for a cited answer or <b class="text-clay-300">Search</b> to inspect chunks.
            </div>
          }

          @for (item of state.searchResults(); track item.chunk_id) {
            <div class="p-4 bg-pine-950/60 border border-pine-700/90 hover:border-sand-500/60 rounded-lg transition-colors">
              <!-- Rank & Citation Header -->
              <div class="flex items-center justify-between mb-2">
                <div class="flex items-center gap-2">
                  <span class="w-5 h-5 rounded-full bg-sand-600/30 text-sand-300 border border-sand-600/60 flex items-center justify-center font-bold text-xs">
                    #{{ item.final_rank }}
                  </span>
                  <span class="text-xs font-semibold text-mist-100">Page {{ item.page_number }}</span>
                  <span class="text-xs text-mist-400 font-mono">(Chunk {{ item.chunk_index }})</span>
                </div>

                <!-- Multi-Stage Score Pills -->
                <div class="flex items-center gap-1.5 font-mono text-[11px]">
                  @if (item.rerank_score !== undefined && item.rerank_score !== null) {
                    <span class="px-2 py-0.5 rounded bg-seafoam-600/25 border border-seafoam-600/60 text-seafoam-300">
                      Rerank: {{ item.rerank_score.toFixed(3) }}
                    </span>
                  }
                  @if (item.rrf_score !== undefined && item.rrf_score !== null) {
                    <span class="px-2 py-0.5 rounded bg-sand-600/25 border border-sand-600/60 text-sand-300">
                      RRF: {{ item.rrf_score.toFixed(4) }}
                    </span>
                  }
                  @if (item.vector_score !== undefined && item.vector_score !== null) {
                    <span class="px-2 py-0.5 rounded bg-clay-600/30 border border-clay-600/65 text-clay-300">
                      Dense: {{ item.vector_score.toFixed(3) }}
                    </span>
                  }
                  @if (item.keyword_score !== undefined && item.keyword_score !== null) {
                    <span class="px-2 py-0.5 rounded bg-pine-800/80 border border-pine-600 text-mist-200">
                      FTS: {{ item.keyword_score.toFixed(3) }}
                    </span>
                  }
                </div>
              </div>

              <!-- Snippet Content (3-line preview with Expand toggle) -->
              <div class="bg-pine-900/80 p-2.5 rounded border border-pine-700/75">
                <p
                  class="text-xs text-mist-200 leading-relaxed font-sans whitespace-pre-line"
                  [class.line-clamp-3]="!isChunkExpanded(item.chunk_id)"
                >
                  {{ item.content }}
                </p>
                @if (item.content.length > 240) {
                  <button
                    type="button"
                    (click)="toggleChunkExpand(item.chunk_id)"
                    class="mt-1.5 text-[11px] font-medium text-sand-300 hover:text-mist-100 transition-colors"
                  >
                    {{ isChunkExpanded(item.chunk_id) ? 'Show less' : 'Expand full excerpt' }}
                  </button>
                }
              </div>
            </div>
          }
        </div>
      }
    </div>
  `,
})
export class SearchDebuggerComponent {
  state = inject(WorkbenchStateService);
  searchQuery = 'What service credit applies if an outage exceeds 30 minutes?';
  sourcesExpanded = signal<boolean>(false);
  private expandedChunkIds = signal<Set<string>>(new Set());

  onSearch(): void {
    this.expandedChunkIds.set(new Set());
    this.state.executeSearch(this.searchQuery);
  }

  onAsk(): void {
    this.sourcesExpanded.set(false);
    this.expandedChunkIds.set(new Set());
    this.state.askQuestion(this.searchQuery);
  }

  toggleSources(): void {
    this.sourcesExpanded.update((v) => !v);
  }

  isChunkExpanded(chunkId: string): boolean {
    return this.expandedChunkIds().has(chunkId);
  }

  toggleChunkExpand(chunkId: string): void {
    const next = new Set(this.expandedChunkIds());
    if (next.has(chunkId)) {
      next.delete(chunkId);
    } else {
      next.add(chunkId);
    }
    this.expandedChunkIds.set(next);
  }
}
