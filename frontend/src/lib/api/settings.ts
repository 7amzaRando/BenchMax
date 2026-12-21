import { fetchJson } from './http'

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

// — Optional LLM judge (refusal benchmarks) —

export interface JudgeConfig {
  api_url: string
  model: string
  enabled: boolean
  api_key_set: boolean
  /** Constant mask ("********"), never a prefix of the stored key. */
  api_key: string
}

export function getJudgeConfig() {
  return fetchJson<JudgeConfig>('/judge')
}

/** Omit api_key to keep the stored key; pass "" to clear it. */
export function setJudgeConfig(body: {
  api_url: string
  model: string
  api_key?: string
  enabled?: boolean
}) {
  return fetchJson<JudgeConfig>('/judge', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

// — Custom benchmarks (user-authored JSON definitions) —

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

interface RescoreResult {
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

interface SampleDetail {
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
