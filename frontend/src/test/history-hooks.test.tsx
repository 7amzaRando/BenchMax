import { renderHook, act, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useRunHistory } from '@/components/history/useRunHistory'
import { BenchMaxProvider } from '@/lib/context'
import * as api from '@/lib/api'

const { toastMock } = vi.hoisted(() => ({ toastMock: vi.fn() }))

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast: toastMock }),
  ToastProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

vi.mock('@/lib/api', () => ({
  loadHistory: vi.fn(() => Promise.resolve({ runs: [], total: 0 })),
  getResumeQueue: vi.fn(() => Promise.resolve({ queue: [] })),
  deleteLeaderboardEntry: vi.fn(() => Promise.resolve({ status: 'Run 1 removed', leaderboard: [] })),
  deleteRuns: vi.fn(() => Promise.resolve({ status: '2 runs removed', leaderboard: [] })),
  clearAllHistory: vi.fn(() => Promise.resolve({ history: [], status: 'cleared' })),
  loadTrustedCard: vi.fn((id: number) => Promise.resolve({ text: `card ${id}` })),
  resumeRun: vi.fn(() => Promise.resolve({ status: 'Run 1 resumed' })),
  cancelResume: vi.fn(() => Promise.resolve({ status: 'Run removed from the queue' })),
  moveQueuedResume: vi.fn(() => Promise.resolve({ status: 'moved' })),
  updateRunNotes: vi.fn((id: number, notes: string) => Promise.resolve({ status: 'ok', notes: String(notes ?? '').slice(0, 2000) })),
}))

const entries = [
  { 'Run ID': 1, Model: 'alpha', Benchmark: 'AIME', Status: 'COMPLETED', Accuracy: '90%', 'Total Tokens': 100 },
  { 'Run ID': 2, Model: 'beta', Benchmark: 'ARC', Status: 'FAILED', Accuracy: '40%', 'Total Tokens': 200 },
  { 'Run ID': 3, Model: 'gamma', Benchmark: 'AIME', Status: 'COMPLETED', Accuracy: '75%', 'Total Tokens': 300 },
] as any

const wrapper = ({ children }: { children: React.ReactNode }) => <BenchMaxProvider>{children}</BenchMaxProvider>

function renderHistory(overrides: Partial<Parameters<typeof useRunHistory>[0]> = {}) {
  const opts = {
    selectedRunId: null,
    onOpenRun: vi.fn(),
    onDetachRun: vi.fn(),
    onClearDetails: vi.fn(),
    setLoadError: vi.fn(),
    ...overrides,
  }
  const rendered = renderHook(() => useRunHistory(opts), { wrapper })
  return { ...rendered, opts }
}

describe('useRunHistory', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
    vi.mocked(api.loadHistory).mockResolvedValue({ runs: entries, total: 3 } as any)
    vi.mocked(api.getResumeQueue).mockResolvedValue({ queue: [] } as any)
    Object.assign(navigator, { clipboard: { writeText: vi.fn(() => Promise.resolve()) } })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('loads runs on mount and derives stats, filtering and sorting', async () => {
    const { result } = renderHistory()
    await waitFor(() => expect(result.current.runs).toHaveLength(3))
    expect(result.current.historyTotal).toBe(3)
    expect(result.current.stats.total_runs).toBe(3)
    expect(result.current.stats.completed_runs).toBe(2)
    expect(result.current.stats.total_tokens_generated).toBe(600)
    expect(result.current.stats.best_accuracy).toMatchObject({ model: 'alpha', benchmark: 'AIME', run_id: 1 })

    act(() => result.current.setHistoryFilter('aime'))
    // default sort is Run ID desc, so the filtered order is 3 then 1
    expect(result.current.filteredRuns.map(r => r['Run ID'])).toEqual([3, 1])

    act(() => result.current.handleSort('Model'))
    expect(result.current.sortColumn).toBe('Model')
    expect(result.current.sortDir).toBe('asc')
    act(() => result.current.handleSort('Model'))
    expect(result.current.sortDir).toBe('desc')
  })

  it('requests every run when the toolbar asks for all (limit 0)', async () => {
    const { result } = renderHistory()
    await waitFor(() => expect(result.current.runs).toHaveLength(3))

    await act(async () => { await result.current.loadRuns(0) })
    // api.loadHistory maps 0 to the server's all=true escape hatch.
    expect(vi.mocked(api.loadHistory)).toHaveBeenLastCalledWith(0)
  })

  it('handles clicking, ctrl-click, shift-click and page selection', async () => {
    const { result, opts } = renderHistory()
    await waitFor(() => expect(result.current.runs).toHaveLength(3))

    act(() => result.current.handleRowClick({} as any, 1, 0))
    expect(opts.onOpenRun).toHaveBeenCalledWith(1)
    expect([...result.current.selectedIds]).toEqual([1])

    act(() => result.current.handleRowClick({ ctrlKey: true } as any, 2, 1))
    expect([...result.current.selectedIds].sort()).toEqual([1, 2])

    // ctrl-click moved the anchor to 2; shift-click on index 2 selects the range 2..1
    act(() => result.current.handleRowClick({ shiftKey: true } as any, 3, 2))
    expect([...result.current.selectedIds].sort()).toEqual([1, 2])

    act(() => result.current.clearSelection())
    expect(result.current.selectedIds.size).toBe(0)

    act(() => result.current.toggleOne(2))
    expect([...result.current.selectedIds]).toEqual([2])

    act(() => result.current.toggleAllOnPage())
    expect([...result.current.selectedIds].sort()).toEqual([1, 2, 3])
    act(() => result.current.toggleAllOnPage())
    expect(result.current.selectedIds.size).toBe(0)
  })

  it('stages a single delete, hides the row, and undoes it', async () => {
    const { result } = renderHistory()
    await waitFor(() => expect(result.current.runs).toHaveLength(3))

    act(() => result.current.handleDeleteRun(1))
    expect(result.current.pendingDelete?.kind).toBe('single')
    expect(result.current.visibleRuns.map(r => r['Run ID'])).toEqual([2, 3])

    act(() => result.current.undoPendingDelete())
    expect(result.current.pendingDelete).toBeNull()
    expect(result.current.visibleRuns).toHaveLength(3)
    expect(vi.mocked(api.deleteLeaderboardEntry)).not.toHaveBeenCalled()
  })

  it('flushes a staged delete immediately', async () => {
    const { result } = renderHistory()
    await waitFor(() => expect(result.current.runs).toHaveLength(3))

    act(() => result.current.handleDeleteRuns([1, 2]))
    expect(result.current.pendingDelete?.kind).toBe('bulk')
    await act(async () => { result.current.flushPendingDeleteNow() })

    expect(vi.mocked(api.deleteRuns)).toHaveBeenCalledWith([1, 2])
    expect(result.current.runs.map(r => r['Run ID'])).toEqual([3])
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ title: 'Runs deleted' }))
  })

  it('executes the delete when the grace timer expires, and reports failures', async () => {
    vi.useFakeTimers()
    const { result } = renderHistory()
    await act(async () => {})
    vi.mocked(api.deleteLeaderboardEntry).mockRejectedValueOnce(new Error('nope'))
    act(() => result.current.handleDeleteRun(1))
    await act(async () => { vi.advanceTimersByTime(8000) })
    expect(vi.mocked(api.deleteLeaderboardEntry)).toHaveBeenCalledWith(1)
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ title: 'Delete failed' }))
    // the row reappears after the failed delete
    expect(result.current.visibleRuns.map(r => r['Run ID'])).toEqual([1, 2, 3])
  })

  it('clears all history', async () => {
    const { result, opts } = renderHistory()
    await waitFor(() => expect(result.current.runs).toHaveLength(3))
    act(() => result.current.handleClear())
    expect(result.current.pendingDelete?.kind).toBe('clear')
    await act(async () => { result.current.flushPendingDeleteNow() })
    expect(vi.mocked(api.clearAllHistory)).toHaveBeenCalledWith('CONFIRM')
    expect(opts.onClearDetails).toHaveBeenCalled()
    expect(result.current.runs).toHaveLength(0)
  })

  it('resumes accepted and refused runs', async () => {
    const { result, opts } = renderHistory()
    await waitFor(() => expect(result.current.runs).toHaveLength(3))

    await act(async () => { await result.current.handleResume(1) })
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ title: 'Resumed' }))

    vi.mocked(api.resumeRun).mockResolvedValueOnce({ status: 'Cannot resume run 1.' } as any)
    await act(async () => { await result.current.handleResume(1) })
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ title: 'Resume failed' }))

    vi.mocked(api.resumeRun).mockRejectedValueOnce(new Error('boom'))
    await act(async () => { await result.current.handleResume(1) })
    expect(opts.setLoadError).toHaveBeenCalledWith('Failed to resume')
  })

  it('cancels and reorders queued runs, including failures', async () => {
    const { result } = renderHistory()
    await waitFor(() => expect(result.current.runs).toHaveLength(3))

    await act(async () => { await result.current.handleCancelQueued(4) })
    expect(vi.mocked(api.cancelResume)).toHaveBeenCalledWith(4)

    vi.mocked(api.cancelResume).mockRejectedValueOnce(new Error('no'))
    await act(async () => { await result.current.handleCancelQueued(4) })
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ title: 'Cannot cancel' }))

    await act(async () => { await result.current.handleMoveQueued(4, 'up') })
    expect(vi.mocked(api.moveQueuedResume)).toHaveBeenCalledWith(4, 'up')

    vi.mocked(api.moveQueuedResume).mockRejectedValueOnce(new Error('no'))
    await act(async () => { await result.current.handleMoveQueued(4, 'down') })
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ title: 'Cannot move' }))
  })

  it('edits and saves notes', async () => {
    const { result } = renderHistory()
    await waitFor(() => expect(result.current.runs).toHaveLength(3))

    act(() => result.current.beginEditNotes(1))
    expect(result.current.editingNotes).toBe(1)
    act(() => result.current.setNotesValue('hello'))
    await act(async () => { await result.current.saveNotes(1) })
    expect(vi.mocked(api.updateRunNotes)).toHaveBeenCalledWith(1, 'hello')
    expect(result.current.runs[0].Notes).toBe('hello')
    expect(result.current.editingNotes).toBeNull()

    // Server caps notes at 2000 chars: the UI must adopt the returned value.
    const longNote = 'x'.repeat(2500)
    vi.mocked(api.updateRunNotes).mockResolvedValueOnce({ status: 'ok', notes: 'x'.repeat(2000) })
    act(() => result.current.beginEditNotes(1))
    act(() => result.current.setNotesValue(longNote))
    await act(async () => { await result.current.saveNotes(1) })
    expect(result.current.runs[0].Notes).toHaveLength(2000)
    expect(result.current.notesValue).toHaveLength(2000)

    vi.mocked(api.updateRunNotes).mockRejectedValueOnce(new Error('no'))
    act(() => result.current.beginEditNotes(2))
    await act(async () => { await result.current.saveNotes(2) })
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ title: 'Failed to save notes' }))
  })

  it('copies text and trusted cards, surfacing failures', async () => {
    const { result } = renderHistory()
    await waitFor(() => expect(result.current.runs).toHaveLength(3))

    await act(async () => { await result.current.copyText('x') })
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith('x')

    await act(async () => { await result.current.copyCard(1) })
    expect(vi.mocked(api.loadTrustedCard)).toHaveBeenCalledWith(1)

    act(() => result.current.toggleOne(1))
    act(() => result.current.toggleOne(2))
    await act(async () => { await result.current.copySelectedCards() })

    vi.mocked(api.loadTrustedCard).mockRejectedValueOnce(new Error('no'))
    await act(async () => { await result.current.copyCard(1) })
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ title: 'Card failed' }))

    vi.mocked(navigator.clipboard.writeText).mockRejectedValueOnce(new Error('blocked'))
    await act(async () => { await result.current.copyText('y') })
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ title: 'Copy failed' }))
  })
})
