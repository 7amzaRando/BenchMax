import { useEffect } from 'react'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import HistoryResultsTab from '@/pages/HistoryResultsTab'
import { BenchMaxProvider, useApp } from '@/lib/context'
import { loadHistory, loadRunDetails, retryFailedSamples, getBenchmarks } from '@/lib/api'
import { productionRunDetails } from './fixtures/productionSamples'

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
    retryFailedSamples: vi.fn(() => Promise.resolve({ run_id: 1, parent_run_id: null, retried: 3, message: 'Retry queued' })),
    downloadAuthorized: vi.fn(() => Promise.resolve()),
  }
})

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast: toastMock }),
  ToastProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

function HistoryTab({ forceHistoryTab = false }: { forceHistoryTab?: boolean }) {
  function Boot() {
    const { dispatch } = useApp()
    useEffect(() => { if (forceHistoryTab) dispatch({ type: 'SET_ACTIVE_TAB', payload: 'history' }) }, [dispatch, forceHistoryTab])
    return <HistoryResultsTab />
  }
  return <BenchMaxProvider><Boot /></BenchMaxProvider>
}

async function openFailedRun(runtimeGenerated = false) {
  const name = runtimeGenerated ? 'RULER' : 'Reasoning mix'
  vi.mocked(loadHistory).mockResolvedValue({ runs: [{
    'Run ID': 1, Model: 'test-model', Benchmark: name, Status: 'COMPLETED',
    Progress: '4/4', Accuracy: '25%', 'Avg TPS': '10.0', 'Avg TTFT': '0.2',
    'Avg Tokens': 100, 'Total Tokens': 400, Created: '2026-11-30',
  }] } as any)
  vi.mocked(loadRunDetails).mockResolvedValue(productionRunDetails({ benchmark_name: name }))
  vi.mocked(getBenchmarks).mockResolvedValue({ benchmarks: [{ label: name, name, runtime_generated: runtimeGenerated } as any] })
  render(<HistoryTab forceHistoryTab />)
  const checkbox = await screen.findByRole('checkbox', { name: 'Select run 1' })
  fireEvent.click(checkbox.closest('[role="listitem"]')!)
  expect(await screen.findByText('Run #1')).toBeInTheDocument()
}

describe('HistoryResultsTab retry-by-failure-type', () => {
  beforeEach(() => {
    localStorage.clear()
    toastMock.mockClear()
    vi.clearAllMocks()
  })

  it('opens the menu with breakdown counts and disables empty buckets', async () => {
    await openFailedRun()
    const toggle = screen.getByRole('button', { name: 'Retry failed by failure type' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const menu = screen.getByRole('menu', { name: 'Retry failure types' })
    const items = menu.querySelectorAll('[role="menuitem"]')
    expect(Array.from(items).map(i => i.textContent)).toEqual(expect.arrayContaining([
      'All failed3', 'Repetition detected1', 'Wrong answer1', 'No answer1',
      'Docker skipped0', 'Extraction failed0', 'Execution failed0', 'Other0',
    ]))
    expect(screen.getByRole('menuitem', { name: /Docker skipped/ })).toBeDisabled()
    expect(screen.getByRole('menuitem', { name: /Wrong answer/ })).toBeEnabled()
  })

  it('posts failure_types:[bucket] for one bucket and an empty body for All failed', async () => {
    await openFailedRun()
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed by failure type' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Wrong answer/ }))
    await waitFor(() => expect(vi.mocked(retryFailedSamples)).toHaveBeenCalledWith(1, { failure_types: ['wrong_answer'] }))
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ title: expect.stringContaining('wrong_answer') }))

    fireEvent.click(screen.getByRole('button', { name: 'Retry failed by failure type' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /All failed/ }))
    await waitFor(() => expect(vi.mocked(retryFailedSamples)).toHaveBeenCalledWith(1, {}))
  })

  it('passes a max-tokens override with the retry', async () => {
    await openFailedRun()
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed by failure type' }))
    fireEvent.change(screen.getByLabelText('Max completion tokens for this retry'), { target: { value: '16384' } })
    fireEvent.click(screen.getByRole('menuitem', { name: /No answer/ }))
    await waitFor(() => expect(vi.mocked(retryFailedSamples)).toHaveBeenCalledWith(
      1, { failure_types: ['no_answer'], max_completion_tokens: 16384 }))
  })

  it('surfaces a 409 refusal as an error toast', async () => {
    vi.mocked(retryFailedSamples).mockRejectedValueOnce(new Error('HTTP 409: Run is already active'))
    await openFailedRun()
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed by failure type' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /All failed/ }))
    await waitFor(() => expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Retry failed', description: 'HTTP 409: Run is already active', variant: 'error',
    })))
  })

  it('disables both retry controls for runtime-generated benchmarks', async () => {
    await openFailedRun(true)
    expect(screen.getByRole('button', { name: 'Retry failed (3)' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Retry failed by failure type' })).toBeDisabled()
  })
})
