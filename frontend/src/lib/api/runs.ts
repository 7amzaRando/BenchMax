import { BASE, fetchJson } from './http'
import type { HardwareMetrics } from './models'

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
  notes?: string;
  quick_test?: boolean;
  disable_repetition_detection?: boolean;
  context_length?: number;
  stream_timeout?: number;
  stream_retries?: number;
  pause_on_no_answer?: boolean;
  aider_auto_lint?: boolean;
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
  notes?: string;
  quick_test?: boolean;
  disable_repetition_detection?: boolean;
  context_length?: number;
  stream_timeout?: number;
  stream_retries?: number;
  pause_on_no_answer?: boolean;
  aider_auto_lint?: boolean;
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
  notes?: string;
  quick_test?: boolean;
  disable_repetition_detection?: boolean;
  context_length?: number;
  stream_timeout?: number;
  stream_retries?: number;
  pause_on_no_answer?: boolean;
  aider_auto_lint?: boolean;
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
    /** Samples with no final answer (cut off mid-thinking), live. */
    no_answer?: number;
    /** Set when the no-answer rate suggests the token budget is too small. */
    reasoning_notice?: {
      run_id: number;
      no_answer: number;
      total: number;
      rate: number;
      max_tokens: number | null;
      auto_pause: boolean;
      message: string;
    } | null;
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
