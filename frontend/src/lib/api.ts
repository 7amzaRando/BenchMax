const BASE = '/api';

const LAN_TOKEN_KEY = 'bm_lan_token';

export function getLanToken(): string | null {
  try {
    if (typeof localStorage === 'undefined') return null;
    return localStorage.getItem(LAN_TOKEN_KEY);
  } catch {
    return null;
  }
}

async function fetchJson<T>(url: string, options?: RequestInit): Promise<T> {
  const token = getLanToken();
  const res = await fetch(`${BASE}${url}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...options?.headers,
    },
  });
  if (!res.ok) {
    const err = await res.text().catch(() => 'Unknown error');
    let msg = err;
    try { const j = JSON.parse(err); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not JSON — keep raw text */ }
    throw new Error(`HTTP ${res.status}: ${msg}`);
  }
  return res.json();
}

/** Content-Disposition is untrusted input: a server or proxy can put path
 *  separators, quotes or control characters in the filename. Reduce it to a
 *  plain basename before handing it to `a.download`, and fall back to a safe
 *  name when nothing usable remains. */
function sanitizeDownloadFilename(value: string): string {
  const basename = value.split(/[\\/]/).pop() ?? ''
  return basename.replace(/[\\/"'\x00-\x1f\x7f]/g, '').trim()
}

/** Fetch a file from /api with the LAN Bearer token attached, then trigger a
 *  browser download. Plain `<a href>` links never carry Authorization, so
 *  they 401 on LAN-gated servers. Honours the server's Content-Disposition
 *  filename when present; otherwise uses `fallbackFilename`. */
export async function downloadAuthorized(path: string, fallbackFilename: string) {
  const token = getLanToken();
  const res = await fetch(`${BASE}${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) {
    const text = await res.text().catch(() => 'Unknown error');
    throw new Error(`HTTP ${res.status}: ${text}`);
  }
  const cd = res.headers.get('content-disposition') || '';
  const match = cd.match(/filename\s*=\s*(?:"([^"]*)"|([^;\s]+))/i);
  const serverName = sanitizeDownloadFilename(match?.[1] ?? match?.[2] ?? '');
  const filename = serverName || sanitizeDownloadFilename(fallbackFilename) || 'download';
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export interface AuthStatus {
  lan_required: boolean;
  password_set: boolean;
  authenticated: boolean;
  /** Runtime LAN switch (records/.lan_enabled). Optional-compatible: older payloads omit it. */
  lan_enabled?: boolean;
}

export function authStatus() {
  return fetchJson<AuthStatus>('/auth/status');
}

/** Flip the runtime LAN access switch (loopback only). Instant, no restart. */
export function setLanAccess(enabled: boolean) {
  return fetchJson<{ status: string; enabled: boolean }>('/lan', {
    method: 'POST',
    body: JSON.stringify({ enabled }),
  });
}

export function authLogin(password: string) {
  return fetchJson<{ token: string }>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ password }),
  });
}

/** Revoke this browser's Bearer token server-side (LAN logout). */
export function logout() {
  return fetchJson<{ status: string; revoked: boolean }>('/auth/logout', {
    method: 'POST',
  });
}

export function authSetup(password: string) {
  return fetchJson<{ status: string }>('/auth/setup', {
    method: 'POST',
    body: JSON.stringify({ password }),
  });
}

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

export interface DatasetEntry {
  Benchmark: string;
  Installed: string;
  Samples: string;
  Size?: string;
  Category?: string;
  Docker?: string;
  Vision?: string;
  Short?: string;
  'Full Dataset'?: string;
  Status?: string;
}

export function scanDatasets() {
  return fetchJson<{ datasets: DatasetEntry[] }>('/datasets');
}

export function installDataset(name: string, hfToken: string = '') {
  return fetchJson<{ status: string }>(`/datasets/install/${encodeURIComponent(name)}`, {
    method: 'POST',
    body: JSON.stringify({ hf_token: hfToken }),
  });
}

export function installAllDatasets(hfToken: string = '') {
  return fetchJson<{ status: string }>('/datasets/install-all', {
    method: 'POST',
    body: JSON.stringify({ hf_token: hfToken }),
  });
}

export function getHfToken() {
  return fetchJson<{ token: string }>('/hf-token');
}

export function setHfToken(token: string) {
  return fetchJson<{ status: string }>('/hf-token', {
    method: 'POST',
    body: JSON.stringify({ token }),
  });
}

interface RunResponse {
  run_id: number | null;
  message: string;
}

interface BatchResponse {
  run_id: number | null;
  batch_id: string | null;
  message: string;
  summary: Record<string, unknown>[];
  batch_id_display: string;
}

export function startRun(params: {
  model: string;
  benchmark: string;
  api_url: string;
  api_key?: string;
  temperature?: number;
  max_tokens?: number;
  system_prompt?: string;
  quick_test?: boolean;
  disable_repetition_detection?: boolean;
  context_length?: number;
  stream_timeout?: number;
  stream_retries?: number;
}) {
  return fetchJson<RunResponse>('/run/start', {
    method: 'POST',
    body: JSON.stringify(params),
  });
}

export function startBatch(params: {
  model: string;
  benchmarks: string[];
  api_url: string;
  api_key?: string;
  temperature?: number;
  max_tokens?: number;
  system_prompt?: string;
  quick_test?: boolean;
  disable_repetition_detection?: boolean;
  context_length?: number;
  stream_timeout?: number;
  stream_retries?: number;
}) {
  return fetchJson<BatchResponse>('/batch/start', {
    method: 'POST',
    body: JSON.stringify(params),
  });
}

export function pauseRun(runId: number) {
  return fetchJson<{ status: string }>(`/run/${runId}/pause`, { method: 'POST' });
}

export function resumeRun(runId: number, params: {
  api_url?: string;
  api_key?: string;
  temperature?: number;
  max_tokens?: number;
  system_prompt?: string;
  quick_test?: boolean;
  disable_repetition_detection?: boolean;
  context_length?: number;
  stream_timeout?: number;
  stream_retries?: number;
} = {}) {
  return fetchJson<{ status: string }>(`/run/${runId}/resume`, {
    method: 'POST',
    body: JSON.stringify(params),
  });
}

export function haltRun(runId: number) {
  return fetchJson<{ status: string }>(`/run/${runId}/halt`, { method: 'POST' });
}

export type FailureType =
  | 'repetition'
  | 'skipped'
  | 'no_answer'
  | 'extraction'
  | 'execution'
  | 'wrong_answer'
  | 'other';

export interface RetryFailedOptions {
  api_url?: string;
  api_key?: string;
  only_skipped?: boolean;
  failure_types?: FailureType[];
  /** One-shot generation budget for this retry pass (e.g. more room for no-answer samples). */
  max_completion_tokens?: number;
}

export function retryFailedSamples(runId: number, opts: RetryFailedOptions = {}) {
  // Back-compat: a bare retry (no filter) posts no body at all, exactly as
  // before the failure-type feature existed.
  const body: Record<string, unknown> = {};
  if (opts.api_url) body.api_url = opts.api_url;
  if (opts.api_key) body.api_key = opts.api_key;
  if (opts.only_skipped) body.only_skipped = true;
  if (opts.failure_types && opts.failure_types.length) body.failure_types = opts.failure_types;
  if (opts.max_completion_tokens) body.max_completion_tokens = opts.max_completion_tokens;
  const init: RequestInit = { method: 'POST' };
  if (Object.keys(body).length) init.body = JSON.stringify(body);
  return fetchJson<{ run_id: number; parent_run_id: number | null; retried: number; message: string }>(
    `/run/${runId}/retry-failed`, init);
}

export interface RunStatus {
  run_id: number;
  model_name: string;
  benchmark_name: string;
  status: string;
  current_index: number;
  total_samples: number;
  samples_completed: number;
  samples_correct: number;
  accuracy: number;
  accuracy_display: string;
  avg_tps: number;
  avg_ttft: number;
  avg_prompt_tps: number;
  total_tokens: number;
  thinking_tokens: number;
  response_tokens: number;
  repetition_warnings: number;
  safety_metrics?: Record<string, unknown>;
  notes?: string;
  created_at?: string;
}

export function getRunStatus(runId: number) {
  return fetchJson<RunStatus>(`/run/${runId}/status`);
}

/** Shape rendered by the Run tab's live-progress card. Both a manual status
 *  refresh (`getRunStatus`) and the poll payload's `run_progress` fold into
 *  this, so keep the fields in sync with both producers. */
export interface DisplayStatus {
  status: string;
  progress: number;
  accuracy: string | number;
  avg_tps: string | number;
  avg_ttft: string | number;
  token_stats: string;
}

/** Hardware metrics from `GET /api/telemetry` and the poll payload's
 *  `telemetry` key — the backend builds both from the same sampled dict. */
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
export interface PollResponse {
  telemetry: HardwareMetrics;
  run_progress: {
    progress: number;
    status_md: string;
    active_task: string;
    /** Backend `build_poll_payload()` currently sends only `status_md`; keep
     *  this optional for forward compatibility with payloads that add it. */
    status?: string;
    current?: number;
    total?: number;
    avg_tps: number | string;
    avg_ttft: number | string;
    accuracy: string;
    token_stats: string;
    eta?: string;
    eta_seconds?: number | null;
  };
  batch_progress: {
    progress: number;
    status_md: string;
    eta: string;
    summary: Record<string, unknown>[];
    batch_id: string;
    completed: number;
    total: number;
    current_benchmark: string;
  };
  /** Backend always includes this (zeroed default when no run is active). */
  anti_loop?: { rejected: number; tokens_saved: number; time_saved_s: number };
  active_run_override?: number | null;
  live_turn?: { run_id: number; turn: number; max_turns: number; elapsed: number; ts: number } | null;
  active_runs?: { run_id: number; model_name: string; benchmark_name: string; status: string; batch_id: string | null; current_index: number; total_samples: number }[];
  resume_queue?: ResumeQueueEntry[];
  /** Present when a run was stopped because Docker was unavailable/crashed. */
  docker_notice?: {
    run_id: number;
    benchmark: string;
    model: string;
    message: string;
    at?: string | null;
  } | null;
  /** Present while a run is waiting for the Docker daemon to restart. */
  docker_wait?: {
    retry: number;
    max_retries: number;
    next_in_s: number;
    message: string;
  } | null;
}

export interface ResumeQueueEntry {
  run_id: number;
  model_name: string;
  benchmark_name: string;
  batch_id: string;
  position: number;
}

export function getResumeQueue() {
  return fetchJson<{ queue: ResumeQueueEntry[] }>('/resume-queue');
}

export function cancelResume(runId: number) {
  return fetchJson<{ status: string }>(`/run/${runId}/cancel-resume`, { method: 'POST' });
}

export function moveQueuedResume(runId: number, direction: 'up' | 'down') {
  return fetchJson<{ status: string }>(`/resume-queue/${runId}/move`, {
    method: 'POST',
    body: JSON.stringify({ direction }),
  });
}

export function poll(activeRunId?: number) {
  const q = activeRunId ? `?active_run_id=${activeRunId}` : '';
  return fetchJson<PollResponse>(`/poll${q}`);
}

export function pollStreamUrl(activeRunId?: number) {
  const q = activeRunId ? `?active_run_id=${activeRunId}` : '';
  return `${BASE}/poll/stream${q}`;
}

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
}

export function loadHistory(limit?: number) {
  // `limit` is the server-side pagination param (0/absent = all, cap 500/page)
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
export const sampleTaskLabel = (s: RunSample): string => sampleTask(s) || '—'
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



interface ModelQueueResponse {
  queue_id: string;
  message: string;
}

export function startModelQueue(params: {
  models: string[];
  benchmarks: string[];
  api_url: string;
  api_key?: string;
  temperature?: number;
  max_tokens?: number;
  system_prompt?: string;
  quick_test?: boolean;
  disable_repetition_detection?: boolean;
  context_length?: number;
  stream_timeout?: number;
  stream_retries?: number;
}) {
  return fetchJson<ModelQueueResponse>('/model-queue/start', {
    method: 'POST',
    body: JSON.stringify(params),
  });
}

export function getActiveModelQueue() {
  return fetchJson<{
    queue_id: string | null;
    models: string[];
    current_model_index: number;
    total_models: number;
    current_benchmark: string;
    status: string;
    message: string;
    sample_progress?: number;
    total_samples?: number;
    accuracy?: string;
    avg_tps?: number;
    avg_ttft?: number;
    token_stats?: string;
  }>('/model-queue/active');
}

export function haltModelQueue() {
  return fetchJson<{ status: string }>('/model-queue/halt', { method: 'POST' });
}

export function skipModelQueue() {
  return fetchJson<{ status: string }>('/model-queue/skip', { method: 'POST' });
}

/** One merged row of the three comparison frames. Extra columns are dynamic. */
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
  'Avg TPS': string;
  'Avg TTFT': string;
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
export type TelemetryData = HardwareMetrics;

export function getTelemetry() {
  return fetchJson<TelemetryData>('/telemetry');
}

// Mirrors the /api/benchmarks payload built from BENCHMARKS + BENCHMARK_META.
// `category`/`samples`/`short` are consumed by the picker and were previously
// hidden behind a cast at the call site.
export interface BenchmarkOption {
  label: string
  name: string
  category?: string
  samples?: number
  short?: string
  docker?: boolean
  docker_partial?: boolean
  runtime_generated?: boolean
  vision?: boolean
}

let _benchmarksCache: { data: { benchmarks: BenchmarkOption[] }; ts: number } | null = null
const BENCHMARKS_CACHE_TTL = 5 * 60 * 1000

export function getBenchmarks() {
  if (_benchmarksCache && Date.now() - _benchmarksCache.ts < BENCHMARKS_CACHE_TTL) {
    return Promise.resolve(_benchmarksCache.data)
  }
  return fetchJson<{ benchmarks: BenchmarkOption[] }>('/benchmarks').then(data => {
    _benchmarksCache = { data, ts: Date.now() }
    return data
  })
}

export function invalidateBenchmarksCache() {
  _benchmarksCache = null
}

// Custom benchmarks can be created from the API/CLI with this tab open, so a
// 5-minute TTL alone is too stale. Revalidate when the user comes back to the
// page; guarded so SSR and non-DOM test runners can import this module safely.
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('focus', invalidateBenchmarksCache);
  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') invalidateBenchmarksCache();
    });
  }
}

export function downloadRuntimes() {
  return fetchJson<{ status: string }>('/docker/build', { method: 'POST' });
}

export function getDockerStatus() {
  return fetchJson<{ available: boolean; image_exists: boolean; message: string }>('/docker/status');
}

export interface ReadinessIssue {
  benchmark: string
  kind: 'dataset' | 'runtime'
  severity?: 'blocking' | 'warning'
  message: string
  action: 'install_dataset' | 'download_runtime'
}

export function checkRunReadiness(params: { benchmarks: string[]; quick_test?: boolean }) {
  return fetchJson<{ ok: boolean; issues: ReadinessIssue[]; warnings?: ReadinessIssue[] }>('/run/check', {
    method: 'POST',
    body: JSON.stringify({ benchmarks: params.benchmarks, quick_test: params.quick_test }),
  })
}

export interface VersionInfo {
  current: string
  latest: string | null
  update_available: boolean
  html_url: string | null
  published_at: string | null
  name: string | null
  notes_excerpt: string | null
  download_url: string | null
  asset_name: string | null
  asset_size: number | null
  checked_at: number
}

export function getVersion(refresh = false) {
  return fetchJson<VersionInfo>(refresh ? '/version?refresh=true' : '/version');
}

export interface McpInfo {
  mounted: boolean
  endpoint: string
  tools: string[]
  stdio_command: string[]
  install_command: string
}

export function getMcpInfo() {
  return fetchJson<McpInfo>('/mcp/info');
}

export function installMcp(body: { clients?: string[]; url?: string; remote?: boolean; uninstall?: boolean }) {
  return fetchJson<{ status: string; action: string; configs: Record<string, string> }>('/mcp/install', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

// — Storage locations (Settings → Data) —

export interface StorageLocation {
  key: string
  label: string
  path: string | null
  exists: boolean
  kind: 'dir' | 'file' | 'builtin'
  note: string
  file_count: number | null
}

export interface StorageLocations {
  mode: 'source' | 'exe'
  app_path: string
  config_root: string
  dataset_dirs: string[]
  locations: StorageLocation[]
}

/** Resolved paths for datasets/benchmarks, correct in both repo and .exe builds. */
export function getStorageLocations() {
  return fetchJson<StorageLocations>('/storage/locations');
}

/** Open a reported folder in the server's file manager. Loopback only. */
export function openStorageFolder(key: string) {
  return fetchJson<{ status: string; path: string }>('/storage/open', {
    method: 'POST',
    body: JSON.stringify({ key }),
  });
}

// — Custom benchmarks (user-authored JSON definitions) —

export interface CustomBenchmarkMeta {
  name: string
  slug: string
  description?: string
  category?: string
  samples: number
  updated_at?: string
}

export interface CustomBenchmarkDoc {
  schema_version: number
  name: string
  slug: string
  description?: string
  category?: string
  samples: Record<string, unknown>[]
  created_at?: string
  updated_at?: string
}

export function listCustomBenchmarks() {
  return fetchJson<{ benchmarks: CustomBenchmarkMeta[] }>('/custom-benchmarks')
}

export function getCustomBenchmark(slug: string) {
  return fetchJson<CustomBenchmarkDoc>(`/custom-benchmarks/${encodeURIComponent(slug)}`)
}

export function createCustomBenchmark(doc: Record<string, unknown>) {
  return fetchJson<{ status: string; benchmark: CustomBenchmarkDoc }>('/custom-benchmarks', {
    method: 'POST',
    body: JSON.stringify(doc),
  })
}

export function updateCustomBenchmark(slug: string, doc: Record<string, unknown>) {
  return fetchJson<{ status: string; benchmark: CustomBenchmarkDoc }>(`/custom-benchmarks/${encodeURIComponent(slug)}`, {
    method: 'PUT',
    body: JSON.stringify(doc),
  })
}

export function deleteCustomBenchmark(slug: string) {
  return fetchJson<{ status: string }>(`/custom-benchmarks/${encodeURIComponent(slug)}`, {
    method: 'DELETE',
  })
}

export function validateCustomBenchmark(doc: Record<string, unknown>) {
  return fetchJson<{ ok: boolean; errors: string[]; samples: number }>('/custom-benchmarks/validate', {
    method: 'POST',
    body: JSON.stringify(doc),
  })
}

// — Re-score finished runs (no model calls) —

export interface RescorePreview {
  run_id: number
  benchmark: string
  mode: 'text' | 'stored-truth' | 'sandbox' | 'unsupported' | string
  reason: string
  eligible: boolean
  result_count: number
  empty_count: number
  status?: string
  sandbox_available?: boolean
}

export interface RescoreResult {
  run_id: number
  benchmark: string
  mode: string
  dry_run: boolean
  status?: 'ok' | 'skipped' | 'unsupported' | string
  reason?: string
  scored: number
  changed: number
  skipped_empty: number
  skipped_no_sample: number
  skipped_aggregate?: number
  skipped_non_gradeable?: number
  before_correct: number
  after_correct: number
  errors: string[]
  diffs?: Array<{ task_id: string; before: boolean; after: boolean }>
  scorer_rev?: string
}

export function getRescorePreview(runId: number) {
  return fetchJson<RescorePreview>(`/run/${runId}/rescore-preview`)
}

export function rescoreRun(runId: number, opts?: { dry_run?: boolean; max_samples?: number }) {
  return fetchJson<RescoreResult>(`/run/${runId}/rescore`, {
    method: 'POST',
    body: JSON.stringify(opts ?? {}),
  })
}

// — Sample inspector —

export interface SampleDetail {
  id: number
  run_id: number
  task_id: string
  correct: boolean
  prompt: string
  raw_response: string
  extracted_code: string
  error_message: string
  error_category: string
  finish_reason: string
  elapsed_time: number
  tps: number
  ttft: number
  thinking_tokens: number
  response_tokens: number
  prompt_tokens: number
  scoring_details: Record<string, unknown>
  sample_meta: Record<string, unknown>
  created_at: string | null
}

export interface SampleMetaResponse {
  run_id: number
  sample_id: number
  task_id: string
  sample_meta: Record<string, unknown>
  scoring_details: Record<string, unknown>
  finish_reason: string
  error_category: string
  attempt_index: number
  retried_task_ids: string | null
  correct: boolean
  error_message: string
}

// Kept for route-coverage: every backend route needs a client wrapper even if
// no component calls it today.
export function getRunSampleDetail(runId: number, taskId: string) {
  return fetchJson<SampleDetail>(`/runs/${runId}/samples/${encodeURIComponent(taskId)}`)
}

export function getRunSampleMeta(runId: number, sampleId: number) {
  return fetchJson<SampleMetaResponse>(`/runs/${runId}/samples/${sampleId}/meta`)
}

// — Data maintenance —

export interface MaintenanceOverview {
  generated_at: string
  database: Record<string, number | string | null>
  backups: Record<string, unknown>
  exports: Record<string, unknown>
  logs: Record<string, unknown>
  hf_cache: Record<string, unknown>
}

export interface MaintenanceResult {
  dry_run?: boolean
  status?: string
  reason?: string
  kept?: unknown
  removed?: unknown
  freed_bytes?: number
  before_bytes?: number
  after_bytes?: number
  duration_s?: number
  [key: string]: unknown
}

export function getMaintenanceOverview() {
  return fetchJson<MaintenanceOverview>('/maintenance/overview')
}

export function runMaintenance(
  action: 'vacuum' | 'prune_exports' | 'prune_backups' | 'hf_prune',
  opts?: { keep?: number; confirm?: boolean; dry_run?: boolean },
) {
  return fetchJson<MaintenanceResult>(`/maintenance/${action}`, {
    method: 'POST',
    body: JSON.stringify(opts ?? {}),
  })
}

// — Scheduled runs —

export interface ScheduleEntry {
  id: number
  name: string | null
  model_name: string
  benchmark_name: string
  cron: string
  cron_description: string
  tz: string
  enabled: boolean
  next_run_at: string | null
  last_run_at: string | null
  last_run_id: number | null
  last_status: string | null
  run_count: number
  created_at: string
  updated_at: string
  params: Record<string, unknown>
}

export function listSchedules() {
  return fetchJson<{ schedules: ScheduleEntry[] }>('/schedules')
}

export function createSchedule(body: {
  name?: string | null
  model: string
  benchmark: string
  cron: string
  tz?: string
  enabled?: boolean
  params?: Record<string, unknown>
}) {
  return fetchJson<ScheduleEntry>('/schedules', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

// Kept for route-coverage (see getRunSampleDetail).
export function getSchedule(id: number) {
  return fetchJson<ScheduleEntry>(`/schedules/${id}`)
}

export function updateSchedule(id: number, body: Record<string, unknown>) {
  return fetchJson<ScheduleEntry>(`/schedules/${id}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  })
}

export function deleteSchedule(id: number) {
  return fetchJson<{ status: string }>(`/schedules/${id}`, { method: 'DELETE' })
}

export function runScheduleNow(id: number) {
  return fetchJson<{ schedule_id: number; run_id: number | null; message: string }>(
    `/schedules/${id}/run-now`, { method: 'POST' },
  )
}

// — Webhooks with event subscriptions —

export interface WebhookEntry {
  id: string
  url: string
  events: string[]
  created_at?: number
}

export interface WebhookEventOption { id: string; label: string }

export function listWebhookEvents() {
  return fetchJson<{ events: WebhookEventOption[] }>('/webhooks/events')
}

export function listWebhooks() {
  return fetchJson<{ webhooks: WebhookEntry[] }>('/webhooks')
}

export function registerWebhook(url: string, events?: string[]) {
  return fetchJson<WebhookEntry>('/webhooks', {
    method: 'POST',
    body: JSON.stringify({ url, events }),
  })
}

export function updateWebhookEvents(id: string, events: string[]) {
  return fetchJson<{ status: string; events: string[] }>(`/webhooks/${id}`, {
    method: 'PATCH',
    body: JSON.stringify({ events }),
  })
}

export function deleteWebhook(id: string) {
  return fetchJson<{ status: string }>(`/webhooks/${id}`, { method: 'DELETE' })
}


