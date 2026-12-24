import { fetchJson } from './http'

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

export interface InstallJobItem {
  benchmark: string;
  status: string;
  message: string;
}

export interface InstallJob {
  job_id: string;
  kind: string;
  benchmarks: string[];
  status: string;
  progress: string;
  message: string;
  items: InstallJobItem[];
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
}

export interface InstallStatus {
  active: InstallJob | null;
  jobs: InstallJob[];
}

export function installDataset(name: string, hfToken: string = '') {
  return fetchJson<{ job_id: string; status: string }>(`/datasets/install/${encodeURIComponent(name)}`, {
    method: 'POST',
    body: JSON.stringify({ hf_token: hfToken }),
  });
}

export function installAllDatasets(hfToken: string = '') {
  return fetchJson<{ job_id: string; status: string }>('/datasets/install-all', {
    method: 'POST',
    body: JSON.stringify({ hf_token: hfToken }),
  });
}

export function getInstallStatus() {
  return fetchJson<InstallStatus>('/datasets/install-status');
}

export function cancelInstallJob(jobId: string) {
  return fetchJson<{ job_id: string; status: string }>(`/datasets/install/${encodeURIComponent(jobId)}/cancel`, {
    method: 'POST',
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

interface BenchmarkOption {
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

interface ReadinessIssue {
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

export interface CustomBenchmarkMeta {
  name: string
  slug: string
  description?: string
  category?: string
  samples: number
  updated_at?: string
}

interface CustomBenchmarkDoc {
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
