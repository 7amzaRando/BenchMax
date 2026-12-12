import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import HistoryResultsTab from '@/pages/HistoryResultsTab'
import { BenchMaxProvider } from '@/lib/context'
import { loadHistory, loadRunDetails, getDiff } from '@/lib/api'
import {
  productionRunDetails, largeRunDetails, maliciousDiffHtml,
} from './fixtures/productionSamples'

const toastMock = vi.fn()

vi.mock('@/lib/api', async (importActual) => {
  const actual = await importActual<typeof import('@/lib/api')>()
  return {
    ...actual,
    loadHistory: vi.fn(() => Promise.resolve({ runs: [] })),
    loadRunDetails: vi.fn(() => Promise.resolve({ summary: '', samples: [], failed_tasks: [] })),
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
    updateRunNotes: vi.fn(() => Promise.resolve({ status: 'ok' })),
    downloadAuthorized: vi.fn(() => Promise.resolve()),
  }
})

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast: toastMock }),
  ToastProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

const seedRuns = [{
  'Run ID': 1, Model: 'test-model', Benchmark: 'Reasoning mix', Status: 'COMPLETED',
  Progress: '4/4', Accuracy: '25%', 'Avg TPS': '10.0', 'Avg TTFT': '0.2',
  'Avg Tokens': 100, 'Total Tokens': 400, Created: '2026-11-30',
}] as any

async function openRun(details = productionRunDetails()) {
  vi.mocked(loadHistory).mockResolvedValue({ runs: seedRuns })
  vi.mocked(loadRunDetails).mockResolvedValue(details)
  render(<BenchMaxProvider><HistoryResultsTab /></BenchMaxProvider>)
  const checkbox = await screen.findByRole('checkbox', { name: 'Select run 1' })
  fireEvent.click(checkbox.closest('[role="listitem"]')!)
  expect(await screen.findByText('Run #1')).toBeInTheDocument()
}

function chooseTask(taskId: string) {
  fireEvent.change(screen.getByLabelText('Task for diff & conversation'), { target: { value: taskId } })
}

describe('HistoryResultsTab with production-shaped run rows', () => {
  beforeEach(() => {
    localStorage.clear()
    toastMock.mockClear()
    vi.clearAllMocks()
    delete (window as any).__pwned
  })

  it('renders legacy-key Task and Error values instead of an empty table', async () => {
    await openRun()
    expect(await screen.findByText('HumanEval/3')).toBeInTheDocument()
    expect(screen.getByText('Repetition detected — model output is looping (sample skipped)')).toBeInTheDocument()
    expect(screen.getByText('NO_ANSWER_ERROR')).toBeInTheDocument()
  })

  it('shows the post-</think> answer in the conversation, never the think text', async () => {
    await openRun()
    chooseTask('AIME/7')
    fireEvent.click(await screen.findByRole('button', { name: /View conversation/ }))
    expect(await screen.findByText('FINAL_ANSWER = 42')).toBeInTheDocument()
    expect(screen.queryByText(/probably 12/)).not.toBeInTheDocument()
    expect(screen.queryByText(/I should multiply/)).not.toBeInTheDocument()
  })

  it('flags malformed turns with a visible alert instead of crashing', async () => {
    await openRun()
    chooseTask('ZebraLogic/2')
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not be read/)
    expect(screen.queryByRole('button', { name: /View conversation/ })).not.toBeInTheDocument()
  })

  it('sanitizes malicious diff HTML from getDiff before rendering it', async () => {
    await openRun()
    vi.mocked(getDiff).mockResolvedValue({ html: maliciousDiffHtml })
    chooseTask('HumanEval/3')
    fireEvent.click(screen.getByRole('button', { name: 'Generate diff' }))
    expect(await screen.findByText('safe diff text')).toBeInTheDocument()
    expect(document.querySelector('script')).toBeNull()
    expect(document.querySelector('img')?.hasAttribute('onerror')).toBe(false)
    expect((window as any).__pwned).toBeUndefined()
  })

  it('offers Load all samples for a capped sample_limit and refetches without it', async () => {
    await openRun(largeRunDetails())
    const loadAll = await screen.findByRole('button', { name: /Load all samples/ })
    expect(loadAll).toHaveTextContent('Showing 200 of 237')
    vi.mocked(loadRunDetails).mockClear()
    fireEvent.click(loadAll)
    await waitFor(() => expect(vi.mocked(loadRunDetails)).toHaveBeenCalledWith(1, undefined))
  })

  it('hides empty Error/Elapsed columns and sorts questions by a header', async () => {
    await openRun({
      summary: '', failed_tasks: [], selected_failed: null,
      token_chart: [], ttft_histogram: [], tps_histogram: [], category_chart: [],
      samples: [
        { ID: 1, Task: 'a/1', Correct: '✅', TPS: 10, 'TTFT (s)': 0.2 },
        { ID: 2, Task: 'a/2', Correct: '❌', TPS: 30, 'TTFT (s)': 0.1 },
      ],
    } as never)
    // No sample carries an error or an elapsed time → those columns are dropped.
    expect(screen.queryByRole('columnheader', { name: 'Error' })).not.toBeInTheDocument()
    expect(screen.queryByRole('columnheader', { name: 'Elapsed' })).not.toBeInTheDocument()

    // Numeric columns sort descending on first click (highest TPS first).
    fireEvent.click(screen.getByRole('button', { name: 'TPS' }))
    const tpsHeader = screen.getByRole('columnheader', { name: /TPS/ })
    expect(tpsHeader).toHaveAttribute('aria-sort', 'descending')
    const tasks = screen.getAllByRole('button', { name: /Inspect sample/ }).map(b => b.textContent)
    expect(tasks).toEqual(['a/2', 'a/1'])
  })
})
