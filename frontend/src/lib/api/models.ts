import { fetchJson } from './http'

export interface ModelMetadata {
  context_length?: number | string;
  loaded_context_length?: number | string;
  max_context_length?: number | string;
  context_window?: number | string;
  quantization?: string | { name?: string; bits_per_weight?: number } | null;
  quant?: string | null;
  [key: string]: unknown;
}

/** Providers expose context length under different keys — one typed accessor.
 * Prefers the loaded context (what inference actually uses) over the model max. */

export function modelContextLength(m: ModelMetadata | undefined | null): number | string | null {
  if (!m) return null
  for (const v of [m.loaded_context_length, m.context_length, m.max_context_length, m.context_window]) {
    if (v !== undefined && v !== null && v !== '') return v
  }
  return null
}

/** LM Studio /api/v0 returns a string, /api/v1 a {name, bits_per_weight} object. */

export function normalizeQuantization(value: unknown): string | null {
  if (typeof value === 'string') return value.trim() || null
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    const name = (value as { name?: unknown }).name
    if (typeof name === 'string' && name.trim()) return name.trim()
  }
  return null
}

export function modelQuantization(m: ModelMetadata | undefined | null): string | null {
  if (!m) return null
  return normalizeQuantization(m.quantization) ?? normalizeQuantization(m.quant)
}

interface ConnectResult {
  status: string;
  models: { id: string; Model: string }[];
  choices: string[];
  selected: string | null;
  metadata: Record<string, ModelMetadata>;
}

export function health() {
  return fetchJson<{ status: string }>('/health');
}

export function connectLMStudio(apiUrl: string, apiKey: string = '') {
  return fetchJson<ConnectResult>('/connect', {
    method: 'POST',
    body: JSON.stringify({ api_url: apiUrl, api_key: apiKey }),
  });
}

export interface HardwareMetrics {
  cpu_percent: number;
  ram_used_gb: number;
  ram_total_gb: number;
  ram_percent: number;
  gpu_available: boolean;
  gpu_name: string | null;
  gpu_load: number;
  vram_total_mb: number;
  vram_used_mb: number;
  vram_percent: number;
}

/** Mirrors backend `build_poll_payload()`; shared by REST poll and SSE. */

export type TelemetryData = HardwareMetrics;

export function getTelemetry() {
  return fetchJson<TelemetryData>('/telemetry');
}

// Mirrors the /api/benchmarks payload built from BENCHMARKS + BENCHMARK_META.
// `category`/`samples`/`short` are consumed by the picker and were previously
// hidden behind a cast at the call site.
