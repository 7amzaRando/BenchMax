import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { SampleInspectorDrawer } from '@/components/SampleInspectorDrawer'
import HistoryResultsTab from '@/pages/HistoryResultsTab'
import { BenchMaxProvider } from '@/lib/context'
import type { RunSample, SampleMetaResponse } from '@/lib/api'
import {
  loadHistory, loadRunDetails, getRunSampleMeta, getRescorePreview, rescoreRun,
} from '@/lib/api'

// Partial mock: keep the real typed accessors used by both components, mock I/O
// only. getRunSampleMeta is click-driven — no mount-time API calls are added.
vi.mock('@/lib/api', async (importActual) => {
  const actual = await importActual<typeof import('@/lib/api')>()
  return {
    ...actual,
    loadHistory: vi.fn(() => Promise.resolve({ runs: [] })),
    loadRunDetails: vi.fn(() => Promise.resolve({
      summary: '', samples: [], failed_tasks: [], selected_failed: null,
      token_chart: [], ttft_histogram: [], tps_histogram: [], category_chart: [],
    })),
    loadDepthResults: vi.fn(() => Promise.resolve({ results: [] })),
    loadComparison: vi.fn(() => Promise.resolve({ accuracy: [], latency: [], tokens: [] })),
    loadTrustedCard: vi.fn(() => Promise.resolve({ text: 'card' })),
    getRunTelemetry: vi.fn(() => Promise.resolve({
      run_id: 1, enabled: true, summary: { samples: 0 },
      series: { t: [], cpu_percent: [], ram_used_mb: [], ram_percent: [], gpu_load: [], gpu_temp_c: [], vram_used_mb: [], vram_percent: [] },
    })),
    loadBatchSummary: vi.fn(() => Promise.resolve({ summary: [], chart: [], latency_chart: [] })),
    getDiff: vi.fn(() => Promise.resolve({ html: '' })),
    getBenchmarks: vi.fn(() => Promise.resolve({ benchmarks: [] })),
    getResumeQueue: vi.fn(() => Promise.resolve({ queue: [] })),
    updateRunNotes: vi.fn(() => Promise.resolve({ status: 'ok', notes: '' })),
    getRunSampleMeta: vi.fn(() => Promise.resolve({
      run_id: 1, sample_id: 1, task_id: 'HumanEval/3',
      sample_meta: { usage: { prompt_tokens: 11 } }, scoring_details: { server_match: true },
      finish_reason: 'stop', error_category: '', attempt_index: 0, correct: true, error_message: '',
    })),
    getRescorePreview: vi.fn(() => Promise.resolve({
      run_id: 1, benchmark: 'AIME', mode: 'text', reason: '', eligible: true,
      result_count: 5, empty_count: 0,
    })),
    rescoreRun: vi.fn(() => Promise.resolve({
      run_id: 1, benchmark: 'AIME', mode: 'text', dry_run: false,
      scored: 5, changed: 2, skipped_empty: 0, skipped_no_sample: 0,
      before_correct: 1, after_correct: 3, errors: [],
    })),
  }
})

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast: vi.fn() }),
  ToastProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

const sample: RunSample = {
  ID: 1,
  Task: 'HumanEval/3',
  Correct: '✅',
  TPS: 42.5,
  'TTFT (s)': 0.25,
  Elapsed: 1.9,
  Thinking: 10,
  Response: 20,
  Error: '',
}

function fullMeta(overrides: Partial<SampleMetaResponse> = {}): SampleMetaResponse {
  return {
    run_id: 1,
    sample_id: 1,
    task_id: 'HumanEval/3',
    sample_meta: {
      usage: { prompt_tokens: 11, completion_tokens: 22 },
      itl: { p50: 3, p95: 9 },
      tokens_by_phase: { think: 10, answer: 20 },
      raw_sse_sha256: 'deadbeef',
      request_messages: [{ role: 'user', content: 'Write a function' }],
      anti_loop: { triggered: false },
    },
    scoring_details: { server_match: true, score: 1 },
    finish_reason: 'stop',
    error_category: '',
    attempt_index: 0,
    retried_task_ids: null,
    correct: true,
    error_message: '',
    ...overrides,
  }
}

describe('SampleInspectorDrawer', () => {
  beforeEach(() => { vi.clearAllMocks() })

  it('renders identity, timing and highlighted sample-meta sections', () => {
    render(
      <SampleInspectorDrawer open onOpenChange={vi.fn()} sample={sample} meta={fullMeta()} />,
    )
    expect(screen.getByText('Sample inspector')).toBeInTheDocument()
    expect(screen.getByText('HumanEval/3')).toBeInTheDocument()
    expect(screen.getByText('CORRECT')).toBeInTheDocument()
    expect(screen.getByText('42.5')).toBeInTheDocument()
    expect(screen.getByText('0.25')).toBeInTheDocument()
    expect(screen.getByText('1.9')).toBeInTheDocument()
    for (const key of ['usage', 'itl', 'tokens_by_phase', 'raw_sse_sha256', 'request_messages', 'anti_loop']) {
      expect(screen.getByText(key)).toBeInTheDocument()
    }
    // The meta is a nested, readable tree — not a one-line dump.
    expect(screen.getByText('sample_meta:')).toBeInTheDocument()
    expect(screen.getByText('scoring_details:')).toBeInTheDocument()
  })

  it('shows explicit markers for empty sample meta and scoring details', () => {
    render(
      <SampleInspectorDrawer
        open onOpenChange={vi.fn()} sample={sample}
        meta={fullMeta({ sample_meta: {}, scoring_details: {} })}
      />,
    )
    expect(screen.getByText('No sample metadata was recorded for this sample.')).toBeInTheDocument()
    expect(screen.getByText('No scoring details were recorded for this sample.')).toBeInTheDocument()
  })

  it('shows an explicit marker when no meta was loaded at all', () => {
    render(<SampleInspectorDrawer open onOpenChange={vi.fn()} sample={sample} meta={null} />)
    expect(screen.getByText('No sample metadata loaded for this sample.')).toBeInTheDocument()
  })

  it('renders an explicit error and loading state, never a silent blank', () => {
    render(
      <SampleInspectorDrawer
        open onOpenChange={vi.fn()} sample={sample} meta={null}
        loading error="HTTP 500: metadata unavailable"
      />,
    )
    expect(screen.getByRole('alert')).toHaveTextContent('HTTP 500: metadata unavailable')
    expect(screen.getAllByRole('status').length).toBeGreaterThan(0)
  })

  it('closes via the close control', () => {
    const onOpenChange = vi.fn()
    render(<SampleInspectorDrawer open onOpenChange={onOpenChange} sample={sample} meta={fullMeta()} />)
    fireEvent.click(screen.getByRole('button', { name: 'Close sample inspector' }))
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })
})

describe('HistoryResultsTab sample inspector + rescore', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })

  it('opens the drawer with mocked getRunSampleMeta when a Task cell is clicked', async () => {
    const seedRuns = [{
      'Run ID': 1, Model: 'test-model', Benchmark: 'AIME', Status: 'COMPLETED',
      Progress: '5/5', Accuracy: '80%', 'Avg TPS': '10.0', 'Avg TTFT': '0.2',
      'Avg Tokens': 100, 'Total Tokens': 500, Created: '2026-11-30',
    }] as any
    vi.mocked(loadHistory).mockResolvedValue({ runs: seedRuns })
    vi.mocked(loadRunDetails).mockResolvedValue({
      summary: '1 sample', benchmark_name: 'AIME', samples: [sample],
      failed_tasks: [], selected_failed: null, samples_total: 1,
      token_chart: [], ttft_histogram: [], tps_histogram: [], category_chart: [],
    } as any)
    vi.mocked(getRunSampleMeta).mockResolvedValue(fullMeta())

    render(<BenchMaxProvider><HistoryResultsTab /></BenchMaxProvider>)
    const checkbox = await screen.findByRole('checkbox', { name: 'Select run 1' })
    fireEvent.click(checkbox.closest('[role="listitem"]')!)
    await screen.findByText('Run #1')

    // No mount-time metadata fetch.
    expect(vi.mocked(getRunSampleMeta)).not.toHaveBeenCalled()
    fireEvent.click(await screen.findByRole('button', { name: 'Inspect sample HumanEval/3' }))
    expect(await screen.findByText('Sample inspector')).toBeInTheDocument()
    await waitFor(() => expect(vi.mocked(getRunSampleMeta)).toHaveBeenCalledWith(1, 1))
    expect(await screen.findByText('usage')).toBeInTheDocument()
  })

  it('previews, confirms and rescore-refreshes a terminal run', async () => {
    const seedRuns = [{
      'Run ID': 1, Model: 'test-model', Benchmark: 'AIME', Status: 'COMPLETED',
      Progress: '5/5', Accuracy: '80%', 'Avg TPS': '10.0', 'Avg TTFT': '0.2',
      'Avg Tokens': 100, 'Total Tokens': 500, Created: '2026-11-30',
    }] as any
    vi.mocked(loadHistory).mockResolvedValue({ runs: seedRuns })
    render(<BenchMaxProvider><HistoryResultsTab /></BenchMaxProvider>)
    const checkbox = await screen.findByRole('checkbox', { name: 'Select run 1' })
    fireEvent.click(checkbox.closest('[role="listitem"]')!)
    await screen.findByText('Run #1')

    fireEvent.click(screen.getByRole('button', { name: 'Rescore run' }))
    await waitFor(() => expect(vi.mocked(getRescorePreview)).toHaveBeenCalledWith(1))
    expect(await screen.findByText(/no model calls/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Dry run first' }))
    fireEvent.click(screen.getByRole('button', { name: 'Dry run' }))
    await waitFor(() => expect(vi.mocked(rescoreRun)).toHaveBeenCalledWith(1, { dry_run: true }))
  })

  it('does not offer rescore when the preview says the run is ineligible', async () => {
    const seedRuns = [{
      'Run ID': 1, Model: 'test-model', Benchmark: 'AIME', Status: 'COMPLETED',
      Progress: '5/5', Accuracy: '80%', 'Avg TPS': '10.0', 'Avg TTFT': '0.2',
      'Avg Tokens': 100, 'Total Tokens': 500, Created: '2026-11-30',
    }] as any
    vi.mocked(loadHistory).mockResolvedValue({ runs: seedRuns })
    vi.mocked(getRescorePreview).mockResolvedValue({
      run_id: 1, benchmark: 'AIME', mode: 'unsupported',
      reason: 'No re-scorable text samples', eligible: false, result_count: 0, empty_count: 0,
    })
    render(<BenchMaxProvider><HistoryResultsTab /></BenchMaxProvider>)
    const checkbox = await screen.findByRole('checkbox', { name: 'Select run 1' })
    fireEvent.click(checkbox.closest('[role="listitem"]')!)
    await screen.findByText('Run #1')

    fireEvent.click(screen.getByRole('button', { name: 'Rescore run' }))
    await waitFor(() => expect(vi.mocked(getRescorePreview)).toHaveBeenCalledWith(1))
    expect(screen.queryByText(/no model calls/)).not.toBeInTheDocument()
    expect(vi.mocked(rescoreRun)).not.toHaveBeenCalled()
  })
})
