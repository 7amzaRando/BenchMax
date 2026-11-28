import { useEffect } from 'react'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import RunBenchmarkTab from '@/pages/RunBenchmarkTab'
import { BenchMaxProvider, useApp } from '@/lib/context'
import { getBenchmarks, startRun, startBatch, startModelQueue } from '@/lib/api'

vi.mock('@/lib/api', () => ({
  getBenchmarks: vi.fn(() => Promise.resolve({ benchmarks: [] })),
  checkRunReadiness: vi.fn(() => Promise.resolve({ ok: true, issues: [] })),
  installAllDatasets: vi.fn(() => Promise.resolve({ status: 'ok' })),
  downloadRuntimes: vi.fn(() => Promise.resolve({ status: 'ok' })),
  startRun: vi.fn(() => Promise.resolve({ run_id: 1, message: 'started' })),
  startBatch: vi.fn(() => Promise.resolve({ run_id: 1, batch_id: 'b1', message: 'started', summary: [], batch_id_display: 'b1' })),
  startModelQueue: vi.fn(() => Promise.resolve({ queue_id: 'q1', message: 'queued' })),
  getRunStatus: vi.fn(() => Promise.resolve({ status: 'RUNNING', current_index: 0, total_samples: 0 })),
  pauseRun: vi.fn(() => Promise.resolve({ status: 'paused' })),
  resumeRun: vi.fn(() => Promise.resolve({ status: 'resumed' })),
  haltRun: vi.fn(() => Promise.resolve({ status: 'halted' })),
  getActiveModelQueue: vi.fn(() => Promise.resolve({ queue_id: null, status: 'idle' })),
  haltModelQueue: vi.fn(() => Promise.resolve({ status: 'halted' })),
  skipModelQueue: vi.fn(() => Promise.resolve({ status: 'skipped' })),
  getDockerStatus: vi.fn(() => Promise.resolve({ available: true, image_exists: true, message: 'Docker image ready.' })),
  loadHistory: vi.fn(() => Promise.resolve({ runs: [] })),
}))

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast: vi.fn() }),
  ToastProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

function renderWithProvider(ui: React.ReactElement) { return render(<BenchMaxProvider>{ui}</BenchMaxProvider>) }

// Start is disabled until connected; tests that click Start render inside a
// wrapper that marks the connection live on mount.
function renderConnected(ui: React.ReactElement, models = ['test-model']) {
  function Boot() {
    const { dispatch } = useApp()
    useEffect(() => {
      dispatch({ type: 'SET_CONNECTION', payload: { connected: true, models, selectedModel: models[0] } })
    }, [dispatch, models])
    return <>{ui}</>
  }
  return render(<BenchMaxProvider><Boot /></BenchMaxProvider>)
}

const bench = (name: string, extra: Record<string, unknown> = {}) => ({
  label: name, name, category: 'Reasoning', docker: false, samples: 90, short: 'Math', ...extra,
})

describe('RunBenchmarkTab — unified composer', () => {
  beforeEach(() => { localStorage.clear(); vi.clearAllMocks() })

  it('renders one Run plan (no mode tabs)', () => {
    renderWithProvider(<RunBenchmarkTab />)
    expect(screen.getByText('Run plan')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Single' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Batch' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Model queue' })).not.toBeInTheDocument()
  })

  it('renders the benchmark search and filter inputs', () => {
    renderWithProvider(<RunBenchmarkTab />)
    expect(screen.getByPlaceholderText('Search benchmarks…')).toBeInTheDocument()
    expect(screen.getByPlaceholderText('Filter models…')).toBeInTheDocument()
  })

  it('shows Not connected when not connected', () => {
    renderWithProvider(<RunBenchmarkTab />)
    expect(screen.getByText('Not connected')).toBeInTheDocument()
  })

  it('shows a partial-Docker badge for the selected benchmark', async () => {
    vi.mocked(getBenchmarks).mockResolvedValueOnce({ benchmarks: [bench('LiveBench', { docker_partial: true, category: 'Composite', short: 'Meta-benchmark' })] } as any)
    renderWithProvider(<RunBenchmarkTab />)
    expect(await screen.findByText('◐ Docker · partial')).toBeInTheDocument()
  })

  it('shows a vision badge for the selected benchmark', async () => {
    vi.mocked(getBenchmarks).mockResolvedValueOnce({ benchmarks: [bench('MMMU-Pro', { category: 'Vision', vision: true, samples: 1200, short: 'Multimodal MCQ' })] } as any)
    renderWithProvider(<RunBenchmarkTab />)
    expect(await screen.findByText('👁 Vision')).toBeInTheDocument()
  })

  it('marks vision only where selected — header, detail and row marker', async () => {
    vi.mocked(getBenchmarks).mockResolvedValueOnce({ benchmarks: [
      bench('MMMU-Pro', { category: 'Vision', vision: true, samples: 1200, short: 'Multimodal MCQ' }),
      bench('AIME'),
    ] } as any)
    renderWithProvider(<RunBenchmarkTab />)
    await screen.findByRole('checkbox', { name: /MMMU-Pro/ })

    expect(screen.getAllByText('👁 Vision').length).toBeGreaterThan(0)
    expect(screen.getAllByTitle('Requires a vision-capable model').length).toBeGreaterThan(0)

    // All selections are visible at once in the composer: switch to the
    // text-only benchmark and every vision affordance disappears.
    fireEvent.click(screen.getByRole('checkbox', { name: /MMMU-Pro/ }))
    fireEvent.click(screen.getByRole('checkbox', { name: /AIME/ }))
    // Header chip and selected-benchmark detail badge are selection-driven;
    // the unselected row in the catalogue keeps its small category marker.
    expect(screen.queryByText('👁 Vision')).not.toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: /MMMU-Pro/ })).not.toBeChecked()
  })

  it('keeps selections when a category pill filters the list', async () => {
    vi.mocked(getBenchmarks).mockResolvedValueOnce({ benchmarks: [
      bench('HumanEval', { category: 'Coding', docker: true, short: 'Code tests' }),
      bench('AIME'),
    ] } as any)
    renderWithProvider(<RunBenchmarkTab />)
    const aime = await screen.findByRole('checkbox', { name: /AIME/ })
    fireEvent.click(aime)
    expect(screen.getByRole('checkbox', { name: /HumanEval/ })).toBeChecked()
    fireEvent.click(screen.getByRole('button', { name: 'Reasoning' }))
    // The filtered catalogue no longer shows HumanEval, but the ordered
    // selection strip does — filtering must never change the run plan.
    expect(screen.getByRole('button', { name: 'Remove HumanEval' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Remove AIME' })).toBeInTheDocument()
  })

  it('starts the selected benchmark after a category filter', async () => {
    vi.mocked(getBenchmarks).mockResolvedValueOnce({ benchmarks: [
      bench('HumanEval', { category: 'Coding', docker: true, short: 'Code tests' }),
      bench('AIME'),
    ] } as any)
    renderConnected(<RunBenchmarkTab />)
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /test-model/ })).toBeChecked())
    fireEvent.click(await screen.findByRole('checkbox', { name: /HumanEval/ }))
    fireEvent.click(await screen.findByRole('checkbox', { name: /AIME/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Reasoning' }))
    const startBtn = screen.getByRole('button', { name: 'Start benchmark' })
    await waitFor(() => expect(startBtn).not.toBeDisabled())
    fireEvent.click(startBtn)
    await waitFor(() => expect(vi.mocked(startRun)).toHaveBeenCalledTimes(1))
    expect(vi.mocked(startRun).mock.calls[0][0]).toMatchObject({ benchmark: 'AIME', model: 'test-model' })
  })

  it('derives a batch from one model and two benchmarks', async () => {
    vi.mocked(getBenchmarks).mockResolvedValueOnce({ benchmarks: [bench('HumanEval', { category: 'Coding' }), bench('AIME')] } as any)
    renderConnected(<RunBenchmarkTab />)
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /test-model/ })).toBeChecked())
    fireEvent.click(await screen.findByRole('checkbox', { name: /AIME/ }))
    const startBtn = screen.getByRole('button', { name: 'Start batch (2)' })
    fireEvent.click(startBtn)
    await waitFor(() => expect(vi.mocked(startBatch)).toHaveBeenCalledTimes(1))
    expect(vi.mocked(startBatch).mock.calls[0][0]).toMatchObject({ model: 'test-model', benchmarks: ['HumanEval', 'AIME'] })
    expect(vi.mocked(startRun)).not.toHaveBeenCalled()
  })

  it('derives a model queue from two models and one benchmark', async () => {
    vi.mocked(getBenchmarks).mockResolvedValueOnce({ benchmarks: [bench('AIME')] } as any)
    renderConnected(<RunBenchmarkTab />, ['model-a', 'model-b'])
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /model-a/ })).toBeChecked())
    fireEvent.click(screen.getByRole('checkbox', { name: /model-b/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Start queue (2×1)' }))
    await waitFor(() => expect(vi.mocked(startModelQueue)).toHaveBeenCalledTimes(1))
    expect(vi.mocked(startModelQueue).mock.calls[0][0]).toMatchObject({ models: ['model-a', 'model-b'], benchmarks: ['AIME'] })
  })

  it('uses the queue for a single model when "Load models before running" is checked', async () => {
    vi.mocked(getBenchmarks).mockResolvedValueOnce({ benchmarks: [bench('AIME')] } as any)
    renderConnected(<RunBenchmarkTab />)
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /test-model/ })).toBeChecked())
    fireEvent.click(screen.getByRole('checkbox', { name: /Load models before running/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Start queue (1×1)' }))
    await waitFor(() => expect(vi.mocked(startModelQueue)).toHaveBeenCalledTimes(1))
    expect(vi.mocked(startModelQueue).mock.calls[0][0]).toMatchObject({ models: ['test-model'], benchmarks: ['AIME'] })
  })
})
