import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { HistoryToolbar } from '@/components/history/HistoryToolbar'
import { PendingDeleteBar } from '@/components/history/PendingDeleteBar'
import { SplitHandle } from '@/components/history/SplitHandle'
import { useSplitPane } from '@/components/history/useSplitPane'
import * as api from '@/lib/api'
import type { RunHistoryController } from '@/components/history/useRunHistory'

vi.mock('@/lib/api', () => ({
  downloadAuthorized: vi.fn(() => Promise.resolve()),
}))

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast: vi.fn() }),
  ToastProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

/** Minimal controller double: only the members HistoryToolbar reads. */
function makeHistory(overrides: Record<string, unknown> = {}): RunHistoryController {
  return {
    runs: [],
    visibleRuns: [],
    filteredRuns: [],
    historyTotal: 0,
    selectedIds: new Set<number>(),
    historyFilter: '',
    setHistoryFilter: vi.fn(),
    loadRuns: vi.fn(),
    copySelectedCards: vi.fn(),
    setDeleteTargets: vi.fn(),
    clearSelection: vi.fn(),
    resumeQueue: [],
    handleMoveQueued: vi.fn(),
    handleCancelQueued: vi.fn(),
    ...overrides,
  } as unknown as RunHistoryController
}

function renderToolbar(history: RunHistoryController, onCompareSelected = vi.fn()) {
  return render(
    <HistoryToolbar
      history={history}
      exportFormat="CSV"
      onExportFormatChange={vi.fn()}
      selFormat="CSV"
      onSelFormatChange={vi.fn()}
      onCompareSelected={onCompareSelected}
    />,
  )
}

describe('HistoryToolbar', () => {
  beforeEach(() => vi.clearAllMocks())

  it('exports all runs and refreshes the list', async () => {
    const history = makeHistory()
    renderToolbar(history)
    fireEvent.click(screen.getByRole('button', { name: 'Export all' }))
    await waitFor(() =>
      expect(vi.mocked(api.downloadAuthorized)).toHaveBeenCalledWith('/export/history?format=CSV', 'all_history.csv'),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    expect(history.loadRuns).toHaveBeenCalledTimes(1)
  })

  it('filters and clears the filter', () => {
    const history = makeHistory({ historyFilter: 'abc' })
    renderToolbar(history)
    fireEvent.change(screen.getByPlaceholderText(/Filter by model, benchmark or status/), { target: { value: 'xyz' } })
    expect(history.setHistoryFilter).toHaveBeenCalledWith('xyz')
    fireEvent.click(screen.getByLabelText('Clear filter'))
    expect(history.setHistoryFilter).toHaveBeenCalledWith('')
  })

  it('drives the bulk-selection bar', async () => {
    const history = makeHistory({ selectedIds: new Set([2, 1]) })
    const onCompare = vi.fn()
    renderToolbar(history, onCompare)
    fireEvent.click(screen.getByRole('button', { name: 'Compare selected' }))
    expect(onCompare).toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Copy 2 cards' }))
    expect(history.copySelectedCards).toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    expect(history.setDeleteTargets).toHaveBeenCalledWith([1, 2])
    fireEvent.click(screen.getByRole('button', { name: 'Clear' }))
    expect(history.clearSelection).toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Export selected' }))
    await waitFor(() =>
      expect(vi.mocked(api.downloadAuthorized)).toHaveBeenCalledWith(
        '/export/selected?run_ids=1,2&format=CSV',
        'selected_runs.csv',
      ),
    )
  })

  it('offers Load all when the page is bounded and reorders the resume queue', () => {
    const history = makeHistory({
      runs: [1],
      historyTotal: 10,
      resumeQueue: [
        { run_id: 5, position: 1, benchmark_name: 'ARC', model_name: 'm' },
        { run_id: 6, position: 2, benchmark_name: 'AIME', model_name: 'n' },
      ],
    })
    renderToolbar(history)
    fireEvent.click(screen.getByRole('button', { name: 'Load all 10 runs' }))
    expect(history.loadRuns).toHaveBeenCalledWith(0)
    fireEvent.click(screen.getByLabelText('Move run 6 up'))
    expect(history.handleMoveQueued).toHaveBeenCalledWith(6, 'up')
    fireEvent.click(screen.getByLabelText('Cancel queued run 5'))
    expect(history.handleCancelQueued).toHaveBeenCalledWith(5)
  })
})

describe('PendingDeleteBar', () => {
  it('shows the plural banner and fires both actions', () => {
    const onUndo = vi.fn()
    const onDeleteNow = vi.fn()
    render(<PendingDeleteBar kind="bulk" count={3} seconds={8} onUndo={onUndo} onDeleteNow={onDeleteNow} />)
    expect(screen.getByText('3 runs pending deletion')).toBeInTheDocument()
    expect(screen.getByText(/Server deletion in 8s/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete now (8s)' }))
    expect(onUndo).toHaveBeenCalled()
    expect(onDeleteNow).toHaveBeenCalled()
  })

  it('uses singular wording and the clear-all variant', () => {
    const { rerender } = render(<PendingDeleteBar kind="single" count={1} seconds={5} onUndo={vi.fn()} onDeleteNow={vi.fn()} />)
    expect(screen.getByText('1 run pending deletion')).toBeInTheDocument()
    rerender(<PendingDeleteBar kind="clear" count={0} seconds={5} onUndo={vi.fn()} onDeleteNow={vi.fn()} />)
    expect(screen.getByText('All history pending deletion')).toBeInTheDocument()
    expect(screen.getByText(/undo to keep everything/)).toBeInTheDocument()
  })
})

describe('SplitHandle + useSplitPane', () => {
  function Harness() {
    const split = useSplitPane()
    return (
      <div ref={split.splitRef}>
        <SplitHandle split={split} />
      </div>
    )
  }

  beforeEach(() => localStorage.clear())

  it('starts at the stored value and falls back for invalid values', () => {
    localStorage.setItem('benchmax-history-split', '30')
    const { unmount } = render(<Harness />)
    expect(screen.getByRole('separator')).toHaveAttribute('aria-valuenow', '30')
    unmount()
    localStorage.setItem('benchmax-history-split', '999')
    render(<Harness />)
    expect(screen.getByRole('separator')).toHaveAttribute('aria-valuenow', '45')
  })

  it('resizes with the keyboard, clamps, and resets on double-click', () => {
    render(<Harness />)
    const sep = screen.getByRole('separator')
    fireEvent.keyDown(sep, { key: 'ArrowRight' })
    fireEvent.keyDown(sep, { key: 'ArrowRight' })
    expect(sep).toHaveAttribute('aria-valuenow', '49')
    expect(localStorage.getItem('benchmax-history-split')).toBe('49')
    fireEvent.keyDown(sep, { key: 'Enter' }) // ignored key
    expect(sep).toHaveAttribute('aria-valuenow', '49')
    fireEvent.doubleClick(sep)
    expect(sep).toHaveAttribute('aria-valuenow', '45')
  })

  it('handles a pointer drag', () => {
    render(<Harness />)
    const sep = screen.getByRole('separator')
    fireEvent.pointerDown(sep, { pointerId: 1 })
    fireEvent.pointerMove(sep, { pointerId: 1, clientX: 100 })
    fireEvent.pointerUp(sep, { pointerId: 1 })
    expect(sep).toHaveAttribute('aria-valuenow', '45')
  })
})
