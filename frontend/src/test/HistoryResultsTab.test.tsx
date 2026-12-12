import { useEffect } from 'react'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import HistoryResultsTab from '@/pages/HistoryResultsTab'
import { BenchMaxProvider, useApp } from '@/lib/context'
import { loadHistory, loadRunDetails, getResumeQueue, cancelResume, moveQueuedResume, resumeRun } from '@/lib/api'

// Partial mock: keep the real typed accessors used by the page, mock only I/O.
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
      run_id: 1, enabled: true,
      summary: { samples: 0 },
      series: { t: [], cpu_percent: [], ram_used_mb: [], ram_percent: [], gpu_load: [], gpu_temp_c: [], vram_used_mb: [], vram_percent: [] },
    })),
    loadBatchSummary: vi.fn(() => Promise.resolve({ summary: [], chart: [], latency_chart: [] })),
    resumeRun: vi.fn(() => Promise.resolve({ status: 'resumed' })),
    updateRunNotes: vi.fn(() => Promise.resolve({ status: 'ok', notes: '' })),
    getDiff: vi.fn(() => Promise.resolve({ html: '' })),
    getBenchmarks: vi.fn(() => Promise.resolve({ benchmarks: [] })),
    getResumeQueue: vi.fn(() => Promise.resolve({ queue: [] })),
    cancelResume: vi.fn(() => Promise.resolve({ status: 'Run removed from the queue' })),
    moveQueuedResume: vi.fn(() => Promise.resolve({ status: 'Run moved up in the queue' })),
    clearAllHistory: vi.fn(() => Promise.resolve({ history: [], leaderboard: [], status: 'cleared' })),
    deleteLeaderboardEntry: vi.fn(() => Promise.resolve({ leaderboard: [], status: 'deleted' })),
    deleteRuns: vi.fn(() => Promise.resolve({ leaderboard: [], status: 'deleted' })),
  }
})

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast: vi.fn() }),
  ToastProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

function renderWithProvider(ui: React.ReactElement) { return render(<BenchMaxProvider>{ui}</BenchMaxProvider>) }

describe('HistoryResultsTab', () => {
  beforeEach(() => { localStorage.clear() })
  it('renders the All runs heading', () => {
    renderWithProvider(<HistoryResultsTab />)
    expect(screen.getByText('All runs')).toBeInTheDocument()
  })
  it('renders the history filter input', () => {
    renderWithProvider(<HistoryResultsTab />)
    expect(screen.getByPlaceholderText('Filter by model, benchmark or status…')).toBeInTheDocument()
  })
  it('shows the empty state when no runs exist', async () => {
    renderWithProvider(<HistoryResultsTab />)
    expect(await screen.findByText('No runs yet — start one from the Run tab.')).toBeInTheDocument()
  })
  it('selecting a run enables Compare/Delete and loads run details', async () => {
    const seedRuns = [
      { 'Run ID': 1, Model: 'test-model', Benchmark: 'AIME', Status: 'COMPLETED', Progress: '5/5', Accuracy: '80%', 'Avg TPS': '10.0', 'Avg TTFT': '0.2', 'Avg Tokens': 100, 'Total Tokens': 500, Created: '2026-09-18' },
      { 'Run ID': 2, Model: 'test-model', Benchmark: 'ARC', Status: 'COMPLETED', Progress: '5/5', Accuracy: '60%', 'Avg TPS': '11.0', 'Avg TTFT': '0.3', 'Avg Tokens': 110, 'Total Tokens': 550, Created: '2026-09-18' },
    ] as any
    vi.mocked(loadHistory).mockResolvedValueOnce({ runs: seedRuns })
    vi.mocked(loadRunDetails).mockClear()
    renderWithProvider(<HistoryResultsTab />)
    // Checkbox select surfaces the bulk-action bar with actions enabled.
    const checkbox = await screen.findByRole('checkbox', { name: 'Select run 1' })
    fireEvent.click(checkbox)
    expect(await screen.findByText('1 selected')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Compare selected' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Delete' })).toBeEnabled()
    // Row click (the master-list item) loads the run detail panel.
    fireEvent.click(checkbox.closest('[role="listitem"]')!)
    await waitFor(() => expect(vi.mocked(loadRunDetails)).toHaveBeenCalledWith(1, 200))
    expect(await screen.findByText('Run #1')).toBeInTheDocument()
  })
  it('shows the quantization captured with the run in run details', async () => {
    const seedRuns = [
      { 'Run ID': 1, Model: 'test-model', Benchmark: 'AIME', Status: 'COMPLETED', Progress: '5/5', Accuracy: '80%', 'Avg TPS': '10.0', 'Avg TTFT': '0.2', 'Avg Tokens': 100, 'Total Tokens': 500, Created: '2026-12-06' },
    ] as any
    vi.mocked(loadHistory).mockResolvedValueOnce({ runs: seedRuns })
    vi.mocked(loadRunDetails).mockResolvedValueOnce({
      summary: '', samples: [], failed_tasks: [], selected_failed: null,
      token_chart: [], ttft_histogram: [], tps_histogram: [], category_chart: [],
      run_meta: { model_quantization: 'Q6_K' },
    } as never)
    renderWithProvider(<HistoryResultsTab />)
    const checkbox = await screen.findByRole('checkbox', { name: 'Select run 1' })
    fireEvent.click(checkbox.closest('[role="listitem"]')!)
    expect(await screen.findByTitle('Quantization captured when the run started')).toHaveTextContent('Q6_K')
  })
  it('targets the resumed run and named batch after a History resume', async () => {
    const seedRuns = [
      { 'Run ID': 5, Model: 'test-model', Benchmark: 'AIME', Status: 'PAUSED', Progress: '2/5', Accuracy: '0%', 'Avg TPS': '—', 'Avg TTFT': '—', 'Avg Tokens': 0, 'Total Tokens': 0, Created: '2026-11-01' },
    ] as any
    vi.mocked(loadHistory).mockResolvedValueOnce({ runs: seedRuns })
    vi.mocked(resumeRun).mockResolvedValueOnce({ status: 'Run 5 queued behind the active run — it will start automatically. Batch deadbeef will continue with 2 remaining benchmark(s).' } as never)
    function StateProbe() {
      const { state } = useApp()
      return <div><span data-testid="activeRunId">{String(state.activeRunId)}</span><span data-testid="activeBatchId">{String(state.activeBatchId)}</span></div>
    }
    renderWithProvider(<><StateProbe /><HistoryResultsTab /></>)
    fireEvent.click(await screen.findByRole('button', { name: 'Resume run 5' }))
    await waitFor(() => expect(screen.getByTestId('activeRunId').textContent).toBe('5'))
    expect(screen.getByTestId('activeBatchId').textContent).toBe('deadbeef')
  })
  it('shows the queued-run strip, cancels and reorders via ↑↓', async () => {
    const seedRuns = [
      { 'Run ID': 7, Model: 'test-model', Benchmark: 'HumanEval', Status: 'ERROR', Progress: '3/164', Accuracy: '0%', 'Avg TPS': '—', 'Avg TTFT': '—', 'Avg Tokens': 0, 'Total Tokens': 0, Created: '2026-11-01' },
    ] as any
    vi.mocked(loadHistory).mockResolvedValue({ runs: seedRuns })
    vi.mocked(getResumeQueue).mockResolvedValue({ queue: [
      { run_id: 7, model_name: 'test-model', benchmark_name: 'HumanEval', batch_id: '', position: 1 },
      { run_id: 9, model_name: 'test-model', benchmark_name: 'AIME', batch_id: '', position: 2 },
    ] })
    function SwitchToHistory() {
      const { dispatch } = useApp()
      useEffect(() => { dispatch({ type: 'SET_ACTIVE_TAB', payload: 'history' }) }, [dispatch])
      return null
    }
    renderWithProvider(<><SwitchToHistory /><HistoryResultsTab /></>)
    expect(await screen.findByText('Queued to run')).toBeInTheDocument()
    expect(screen.getByText('#7 HumanEval')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel queued run 7' }))
    await waitFor(() => expect(vi.mocked(cancelResume)).toHaveBeenCalledWith(7))
    fireEvent.click(screen.getByRole('button', { name: 'Move run 9 up' }))
    await waitFor(() => expect(vi.mocked(moveQueuedResume)).toHaveBeenCalledWith(9, 'up'))
  })
})
