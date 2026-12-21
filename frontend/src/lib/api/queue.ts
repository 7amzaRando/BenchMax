import { fetchJson } from './http'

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
  notes?: string;
  pause_on_no_answer?: boolean;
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
