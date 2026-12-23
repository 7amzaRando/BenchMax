import { fetchJson } from './http'
import type { FailureType } from './runs'

export interface HistoryEntry {
  'Run ID': number;
  Model: string;
  Benchmark: string;
  Status: string;
  Progress: string;
  Accuracy: string;
  Needles?: string;
  'Needles Raw'?: string;
  'Avg TPS': string;
  'Avg TTFT': string;
  'Avg Prompt TPS': number;
  'Avg Tokens': number;
  'Median Tokens': number;
  'Total Tokens': number;
  'Context Length'?: string;
  'Context Length Raw'?: number | string;
  'Context K'?: string;
  Duration?: string;
  Batch?: string;
  'Retry Of'?: number | null;
  'Retry Count'?: number;
  'Anti-loop Rejected'?: number;
  'Anti-loop Tokens Saved'?: number;
  'Anti-loop Time Saved S'?: number;
  Notes?: string;
  Created: string;
  'Scoring Rev'?: string;
  'Scoring Stale'?: boolean;
}

export function loadHistory(limit?: number) {
  // The server caps a bare request at one 500-row page. `limit=0` is the
  // explicit "load everything" request (History → Load all), which must use
  // the all=true escape hatch; absent/positive limits stay bounded pages.
  if (limit === 0) {
    return fetchJson<{ runs: HistoryEntry[]; total?: number }>(`/runs?all=true`);
  }
  if (limit && limit > 0) {
    return fetchJson<{ runs: HistoryEntry[]; total?: number }>(`/runs?limit=${encodeURIComponent(limit)}`);
  }
  return fetchJson<{ runs: HistoryEntry[]; total?: number }>(`/runs`);
}

/** One row of `GET /api/runs/{id}`'s `samples` array. Old runs carry snake_case
 *  keys, newer runs the display keys — use the accessors below, never raw
 *  dual-key `||` chains scattered across the UI. Extra scoring columns are
 *  genuinely dynamic (per-benchmark scoring_details), hence the index sig. */

export interface RunSample {
  ID?: number;
  Task?: string;
  task_id?: string;
  Correct?: string | boolean;
  TPS?: number | string;
  tps?: number | string;
  'TTFT (s)'?: number | string;
  ttft?: number | string;
  Tokens?: number;
  Thinking?: number;
  Response?: number;
  Error?: string;
  error_message?: string;
  Elapsed?: number | string;
  elapsed_time?: number | string;
  'ITL p95 (ms)'?: number | string | null;
  'Transport KB'?: number | string | null;
  category?: string;
  Category?: string;
  turns?: unknown;
  [key: string]: unknown;
}

export const sampleTask = (s: RunSample): string => String(s.Task ?? s.task_id ?? '')
/** Display form for task ids. `sampleTask()` deliberately keeps its raw `''`
 *  semantics for keys/filters; use this where an empty string would render as
 *  a blank dropdown option or enable a no-op "Generate diff" button. */

export const sampleTtft = (s: RunSample): string | number => s['TTFT (s)'] ?? s.ttft ?? '—'

export const sampleTps = (s: RunSample): string | number => s.TPS ?? s.tps ?? '—'

export const sampleElapsed = (s: RunSample): string | number => s.Elapsed ?? s.elapsed_time ?? '—'

export const sampleError = (s: RunSample): string => String(s.Error ?? s.error_message ?? '')

export const sampleCategory = (s: RunSample): string => String(s.category ?? s.Category ?? '')

export interface TurnMessage {
  turn: number;
  role: string;
  content: string;
  tool?: string;
  tps?: number;
  ttft?: number;
  thinking_tokens?: number;
  response_tokens?: number;
  prompt_tokens?: number;
  elapsed_time?: number;
  [key: string]: unknown;
}

/** Every consumer dereferences `role`, `content`, and the numeric timing
 *  fields (`tps.toFixed`, `content.length`, …), so a malformed element would
 *  crash the whole conversation pane. Drop bad elements and flag the parse. */

const isOptionalNumber = (v: unknown): boolean =>
  v === undefined || (typeof v === 'number' && Number.isFinite(v))

/** Parse `scoring_details.turns` when it arrives as a JSON string; returns only
 *  well-formed turns plus a flag when any element was dropped or unparseable. */

export function sampleTurns(s: RunSample): { turns: TurnMessage[]; parseError: boolean } {
  const raw = s.turns
  let list: unknown
  if (Array.isArray(raw)) {
    list = raw
  } else if (typeof raw === 'string' && raw.trim()) {
    try {
      list = JSON.parse(raw)
    } catch {
      return { turns: [], parseError: true }
    }
  } else {
    return { turns: [], parseError: false }
  }
  if (!Array.isArray(list)) return { turns: [], parseError: true }

  const turns: TurnMessage[] = []
  let dropped = false
  for (const item of list) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) { dropped = true; continue }
    const t = item as Record<string, unknown>
    if (typeof t.role !== 'string' || typeof t.content !== 'string'
        || !isOptionalNumber(t.turn) || !isOptionalNumber(t.tps) || !isOptionalNumber(t.ttft)
        || !isOptionalNumber(t.thinking_tokens) || !isOptionalNumber(t.response_tokens)
        || !isOptionalNumber(t.prompt_tokens) || !isOptionalNumber(t.elapsed_time)) {
      dropped = true
      continue
    }
    turns.push(t as unknown as TurnMessage)
  }
  return { turns, parseError: dropped }
}

export interface RunDetails {
  summary: string;
  benchmark_name?: string;
  context_length?: number | null;
  samples: RunSample[];
  samples_total?: number;
  sample_offset?: number;
  sample_limit?: number;
  failed_tasks: string[];
  selected_failed: string | null;
  token_chart: Record<string, unknown>[];
  ttft_histogram: Record<string, unknown>[];
  tps_histogram: Record<string, unknown>[];
  category_chart: Record<string, unknown>[];
  // Effective-accuracy chain (retry_of null / retry_count 0 when un-retried)
  effective_correct?: number;
  effective_total?: number;
  effective_accuracy?: number;
  retry_chain?: number[];
  retry_of?: number | null;
  retry_count?: number;
  // Retry-by-failure-type: every bucket is present (0 when empty);
  // failure_total is the sum (what "All failed" would retry).
  failure_breakdown?: Partial<Record<FailureType, number>>;
  failure_total?: number;
  anti_loop?: { rejected: number; tokens_saved: number; time_saved_s: number };
  detection_off?: boolean;
  termination_reason?: string | null;
  started_at?: string | null;
  ended_at?: string | null;
  error_class?: string | null;
  failed_at_index?: number | null;
  run_meta?: Record<string, unknown>;
}

export function loadRunDetails(runId: number, sampleLimit?: number) {
  // `sampleLimit` is the server-side `sample_limit` query param (default 0 = all).
  if (sampleLimit && sampleLimit > 0) {
    return fetchJson<RunDetails>(`/runs/${runId}?sample_limit=${encodeURIComponent(sampleLimit)}`);
  }
  return fetchJson<RunDetails>(`/runs/${runId}`);
}

export function getDiff(runId: number, taskId: string) {
  return fetchJson<{ html: string }>(`/runs/${runId}/diff/${encodeURIComponent(taskId)}`);
}

interface TrustedCard {
  run_id: number;
  text: string;
  display_name: string;
  publisher: string;
  model_id: string;
  arch: string;
  quant: string;
  size_gb: string;
  max_context: number | null;
  loaded_context: number | null;
  hardware: string;
  date: string;
  benchmark: string;
  accuracy: number;
  correct: number;
  total: number;
  status: string;
  quick_test: boolean;
  avg_tps: number;
  avg_prompt_tps: number;
  avg_tokens: number;
  think_pct: number;
  resp_pct: number;
  avg_ttft: number;
}

export function loadTrustedCard(runId: number) {
  return fetchJson<TrustedCard>(`/runs/${runId}/card`);
}

interface RunTelemetrySummary {
  samples: number;
  duration_s: number;
  avg_cpu_percent: number;
  peak_cpu_percent: number;
  avg_ram_mb: number;
  peak_ram_mb: number;
  avg_gpu_load: number;
  peak_gpu_load: number;
  peak_gpu_temp_c: number | null;
  peak_vram_mb: number;
  peak_vram_percent: number;
  vram_total_mb: number | null;
  tokens_total: number;
  tokens_per_gb_vram: number | null;
  avg_tps_per_gb_vram: number | null;
  gpu_name: string | null;
}

interface RunTelemetrySeries {
  t: number[];
  cpu_percent: number[];
  ram_used_mb: number[];
  ram_percent: number[];
  gpu_load: number[];
  gpu_temp_c: (number | null)[];
  vram_used_mb: number[];
  vram_percent: number[];
}

export interface RunTelemetry {
  run_id: number;
  enabled: boolean;
  summary: RunTelemetrySummary;
  series: RunTelemetrySeries;
}

export function getRunTelemetry(runId: number, maxPoints = 600) {
  return fetchJson<RunTelemetry>(`/runs/${runId}/telemetry?max_points=${maxPoints}`);
}

export function updateRunNotes(runId: number, notes: string) {
  return fetchJson<{ status: string; notes: string }>(`/runs/${runId}/notes`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ notes }),
  });
}

export interface DepthResult {
  task_id: string;
  correct: boolean;
  depth: number;
  context_length: number;
}

export function loadDepthResults(runId: number) {
  return fetchJson<{ results: DepthResult[] }>(`/runs/${runId}/depth-results`);
}

export interface BatchSummary {
  summary: Record<string, unknown>[];
  chart: Record<string, unknown>[];
  latency_chart: Record<string, unknown>[];
}

export function loadBatchSummary(batchId: string) {
  return fetchJson<BatchSummary>(`/batch/${batchId}`);
}

export interface ComparisonRow {
  'Run ID'?: number;
  Run?: string | number;
  Model?: string;
  Benchmark?: string;
  Status?: string;
  Accuracy?: number | string;
  Correct?: number | string;
  Total?: number | string;
  'Avg TPS'?: number | string;
  'Avg TTFT (s)'?: number | string;
  'Avg Prompt TPS (t/s)'?: number | string;
  Thinking?: number;
  Response?: number;
  'Total Tokens'?: number;
  'Avg Tokens/Sample'?: number | string;
  'Median Tokens/Sample'?: number | string;
  Skipped?: number;
  [key: string]: unknown;
}

export interface ComparisonResult {
  accuracy: ComparisonRow[];
  latency: ComparisonRow[];
  tokens: ComparisonRow[];
}

export function loadComparison(runIds: string) {
  return fetchJson<ComparisonResult>(`/comparison?run_ids=${encodeURIComponent(runIds)}`);
}

export interface LeaderboardEntry {
  'Run ID': number;
  Model: string;
  Benchmark: string;
  Accuracy: string;
  Needles?: string;
  'Avg TPS': number;
  'Avg TTFT': number;
  'Avg Prompt TPS'?: number;
  Passed: string;
  Tokens: number;
  'Context Length'?: string;
  'Context Length Raw'?: number | string;
  'Context K'?: string;
  Date: string;
  QuickTest?: boolean;
}

export function loadLeaderboard() {
  return fetchJson<{ leaderboard: LeaderboardEntry[] }>('/leaderboard');
}

export function deleteLeaderboardEntry(runId: number) {
  return fetchJson<{ leaderboard: LeaderboardEntry[]; status: string }>(`/leaderboard/${runId}`, {
    method: 'DELETE',
  });
}

export function deleteRuns(runIds: number[]) {
  const ids = [...runIds].sort((a, b) => a - b).join(',');
  return fetchJson<{ leaderboard: LeaderboardEntry[]; status: string }>(`/runs?run_ids=${encodeURIComponent(ids)}`, {
    method: 'DELETE',
  });
}

export function clearAllHistory(confirmText: string) {
  return fetchJson<{ history: HistoryEntry[]; leaderboard: LeaderboardEntry[]; status: string }>('/leaderboard/clear', {
    method: 'POST',
    body: JSON.stringify({ confirm_text: confirmText }),
  });
}

/** Back-compat alias: HardwareMetrics is the shared poll/REST telemetry shape. */
