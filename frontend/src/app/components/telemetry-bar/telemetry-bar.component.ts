import { Component, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { WorkbenchStateService } from '../../services/workbench-state.service';

@Component({
  selector: 'app-telemetry-bar',
  standalone: true,
  imports: [CommonModule],
  template: `
    <header class="bg-gradient-to-r from-[#455452]/95 via-[#50615f]/95 to-[#485756]/95 backdrop-blur border-b border-pine-700/80 px-6 py-3 flex flex-wrap items-center justify-between gap-4">
      <!-- Title & Branding -->
      <div class="flex items-center space-x-3">
        <div class="w-8 h-8 rounded-lg bg-gradient-to-br from-seafoam-600 via-sand-600 to-clay-600 flex items-center justify-center font-bold text-mist-100 shadow-md shadow-black/20">
          DV
        </div>
        <div>
          <h1 class="text-sm font-bold text-mist-100 tracking-wide">DocuVault AI</h1>
          <p class="text-xs text-mist-300">Enterprise Document Intelligence & Hybrid RAG Workbench</p>
        </div>
      </div>

      <!-- Telemetry Metrics & Status Badges -->
      <div class="flex items-center flex-wrap gap-2.5 text-xs font-mono">
        <!-- 100% Free Badge -->
        <div class="flex items-center px-2.5 py-1 rounded-md bg-seafoam-900/85 border border-seafoam-600/60 text-seafoam-300">
          <span class="w-2 h-2 rounded-full bg-seafoam-500 animate-pulse mr-2"></span>
          Mode: 100% Free Tier (\$0.00)
        </div>

        <!-- Latency Telemetry -->
        @if (state.activeDocument(); as doc) {
          <div class="flex items-center px-2.5 py-1 rounded-md bg-pine-900/85 border border-pine-700 text-mist-200">
            <span class="text-mist-400 mr-1.5">Latency:</span>
            <span class="text-sand-300 font-semibold">{{ doc.telemetry.total_time_ms }} ms</span>
          </div>

          <!-- Retry Reflection Count -->
          <div class="flex items-center px-2.5 py-1 rounded-md bg-pine-900/85 border border-pine-700 text-mist-200">
            <span class="text-mist-400 mr-1.5">Reflection Retries:</span>
            <span [class]="doc.telemetry.extraction_retries > 0 ? 'text-sand-300 font-semibold' : 'text-seafoam-300 font-semibold'">
              {{ doc.telemetry.extraction_retries }}
            </span>
          </div>

          <!-- Ingest Tokens -->
          <div class="flex items-center px-2.5 py-1 rounded-md bg-pine-900/85 border border-pine-700 text-mist-200">
            <span class="text-mist-400 mr-1.5">Tokens:</span>
            <span class="text-mist-100">{{ doc.telemetry.estimated_prompt_tokens ?? 0 }} in / {{ doc.telemetry.estimated_completion_tokens ?? 0 }} out</span>
          </div>
        }

        <!-- pgvector Status Indicator -->
        <div class="flex items-center px-2.5 py-1 rounded-md bg-clay-900/75 border border-clay-600/60 text-clay-300">
          <span class="w-1.5 h-1.5 rounded-full bg-clay-500 mr-1.5"></span>
          pgvector: 384d HNSW
        </div>
      </div>
    </header>
  `,
})
export class TelemetryBarComponent {
  state = inject(WorkbenchStateService);
}
