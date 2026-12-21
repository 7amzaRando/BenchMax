import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, beforeAll } from 'vitest'
import LeaderboardTab, { buildModelTrend, trendTime } from '@/pages/LeaderboardTab'
import { BenchMaxProvider, useAppSelector } from '@/lib/context'
import { loadLeaderboard, deleteLeaderboardEntry, downloadAuthorized } from '@/lib/api'

vi.mock('@/lib/api', () => ({
  loadLeaderboard: vi.fn(() => Promise.resolve({ leaderboard: [] })),
  deleteLeaderboardEntry: vi.fn(() => Promise.resolve({ leaderboard: [], status: 'deleted' })),
  downloadAuthorized: vi.fn(() => Promise.resolve()),
}))

const entries = [
  { 'Run ID': 1, Model: 'alpha', Benchmark: 'AIME', Accuracy: 90, 'Avg TPS': 10, 'Avg TTFT': 0.1, Passed: '9/10', Tokens: 100, Date: '2026-12-01', QuickTest: false },
  { 'Run ID': 2, Model: 'beta', Benchmark: 'ARC', Accuracy: 60, 'Avg TPS': 20, 'Avg TTFT': 0.2, Passed: '6/10', Tokens: 200, Date: '2026-12-02', QuickTest: true },
  { 'Run ID': 3, Model: 'gamma', Benchmark: 'AIME', Accuracy: 75, 'Avg TPS': 15, 'Avg TTFT': 0.15, Passed: '7/10', Tokens: 150, Date: '2026-12-03', QuickTest: false },
] as any

function renderWithProvider(ui: React.ReactElement) { return render(<BenchMaxProvider>{ui}</BenchMaxProvider>) }

function firstDataRow() {
  // rows[0] is the header row
  return screen.getAllByRole('row')[1]
}

async function confirmRowDelete(index = 0) {
  fireEvent.click(screen.getAllByRole('button', { name: 'Delete' })[index])
  const dialog = await screen.findByRole('dialog')
  fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
}

describe('LeaderboardTab', () => {
  beforeAll(() => {
    // jsdom has no object URLs; the CSV export path creates and revokes one.
    URL.createObjectURL = vi.fn(() => 'blob:mock') as any
    URL.revokeObjectURL = vi.fn() as any
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  })

  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
    vi.mocked(loadLeaderboard).mockResolvedValue({ leaderboard: [] })
  })

  it('renders header Leaderboard', () => {
    renderWithProvider(<LeaderboardTab />)
    expect(screen.getByText('Leaderboard')).toBeInTheDocument()
  })
  it('renders filter input', () => {
    renderWithProvider(<LeaderboardTab />)
    expect(screen.getByPlaceholderText('Filter by model, benchmark or ID…')).toBeInTheDocument()
  })
  it('shows No completed runs yet when empty', async () => {
    renderWithProvider(<LeaderboardTab />)
    expect(await screen.findByText(/No completed runs yet/)).toBeInTheDocument()
  })

  it('renders seeded entries, filters, hides quick tests and sorts', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    renderWithProvider(<LeaderboardTab />)
    expect(await screen.findByText('alpha')).toBeInTheDocument()
    expect(screen.getByText('beta')).toBeInTheDocument()
    expect(screen.getByText('gamma')).toBeInTheDocument()
    // default: accuracy desc -> alpha (90) first
    expect(firstDataRow()).toHaveTextContent('alpha')

    // filter narrows the table
    fireEvent.change(screen.getByPlaceholderText('Filter by model, benchmark or ID…'), { target: { value: 'beta' } })
    expect(screen.queryByText('alpha')).not.toBeInTheDocument()
    expect(screen.getByText('beta')).toBeInTheDocument()

    // no match shows the filter empty state
    fireEvent.change(screen.getByPlaceholderText('Filter by model, benchmark or ID…'), { target: { value: 'zzz' } })
    expect(screen.getByText('No entries match filter.')).toBeInTheDocument()

    // clear the filter, then hide the quick test entry
    fireEvent.change(screen.getByPlaceholderText('Filter by model, benchmark or ID…'), { target: { value: '' } })
    fireEvent.click(screen.getByRole('checkbox', { name: /Hide quick tests/ }))
    expect(screen.queryByText('beta')).not.toBeInTheDocument()
    expect(screen.getByText('alpha')).toBeInTheDocument()

    // clicking a sortable header changes the sort column and direction
    fireEvent.click(screen.getByRole('button', { name: /Model/ }))
    expect(firstDataRow()).toHaveTextContent('gamma')
    fireEvent.click(screen.getByRole('button', { name: /Model/ }))
    expect(firstDataRow()).toHaveTextContent('alpha')
  })

  it('sorts Passed by pass ratio, not by the concatenated digits', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({
      leaderboard: [
        { ...entries[0], 'Run ID': 10, Model: 'many-wrong', Accuracy: 92.6, Passed: '926/1000' },
        { ...entries[1], 'Run ID': 11, Model: 'perfect', Accuracy: 100, Passed: '5/5' },
      ],
    })
    renderWithProvider(<LeaderboardTab />)
    await screen.findByText('many-wrong')
    fireEvent.click(screen.getByRole('button', { name: /Passed/ }))
    // desc: 100% before 92.6% (the old numeric coercion put 926/1000 first)
    expect(firstDataRow()).toHaveTextContent('perfect')
  })

  it('sorts Model names alphabetically even when they contain digits', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({
      leaderboard: [
        { ...entries[0], 'Run ID': 20, Model: 'ornith-1.5-9b', Accuracy: 50 },
        { ...entries[1], 'Run ID': 21, Model: 'lfm2.5-vl-450m', Accuracy: 50 },
      ],
    })
    renderWithProvider(<LeaderboardTab />)
    await screen.findByText('ornith-1.5-9b')
    fireEvent.click(screen.getByRole('button', { name: /Model/ })) // desc
    expect(firstDataRow()).toHaveTextContent('ornith-1.5-9b')
    fireEvent.click(screen.getByRole('button', { name: /Model/ })) // asc
    expect(firstDataRow()).toHaveTextContent('lfm2.5-vl-450m')
  })

  it('keeps medals tied to accuracy rank when sorted by another column', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    renderWithProvider(<LeaderboardTab />)
    await screen.findByText('alpha')
    fireEvent.click(screen.getByRole('button', { name: /TPS/ })) // desc: beta(20) first
    const row = firstDataRow()
    expect(row).toHaveTextContent('beta')
    // beta has the lowest accuracy, so its medal is rank 3, not rank 1
    expect(within(row).getByText('3', { selector: 'span' })).toBeInTheDocument()
  })

  it('toggles the trend panel and renders each chart mode', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    renderWithProvider(<LeaderboardTab />)
    await screen.findByText('alpha')
    fireEvent.click(screen.getByRole('button', { name: 'Trend' }))
    expect(screen.getByText('Performance trend')).toBeInTheDocument()
    expect(screen.getByText(/Select a model to see accuracy over time/)).toBeInTheDocument()

    const selects = screen.getAllByRole('combobox')
    // [0] export format, [1] trend model, [2] trend benchmark
    fireEvent.change(selects[1], { target: { value: 'alpha' } })
    expect(screen.getByRole('img', { name: 'Latest accuracy per benchmark for the selected model' })).toBeInTheDocument()

    fireEvent.change(selects[2], { target: { value: 'AIME' } })
    expect(screen.getByText('Need at least 2 runs of AIME for a trend.')).toBeInTheDocument()

    fireEvent.change(selects[1], { target: { value: '' } })
    expect(screen.getByRole('img', { name: /Average accuracy per model for AIME/ })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Hide trend' }))
    expect(screen.queryByText('Performance trend')).not.toBeInTheDocument()
  })

  it('draws a time line only when a model and benchmark have repeated runs', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({
      leaderboard: [
        { ...entries[0], 'Run ID': 30, Model: 'alpha', Benchmark: 'AIME', Accuracy: 40, Date: '2026-12-01 10:00' },
        { ...entries[0], 'Run ID': 31, Model: 'alpha', Benchmark: 'AIME', Accuracy: 80, Date: '2026-12-02 10:00' },
      ],
    })
    renderWithProvider(<LeaderboardTab />)
    await screen.findAllByText('alpha')
    fireEvent.click(screen.getByRole('button', { name: 'Trend' }))
    const selects = screen.getAllByRole('combobox')
    fireEvent.change(selects[1], { target: { value: 'alpha' } })
    fireEvent.change(selects[2], { target: { value: 'AIME' } })
    expect(screen.getByRole('img', { name: 'Accuracy over time for AIME' })).toBeInTheDocument()
  })

  it('exports browser-side and server-side in the selected format', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    renderWithProvider(<LeaderboardTab />)
    await screen.findByText('alpha')

    fireEvent.click(screen.getByRole('button', { name: 'Download (browser-side)' }))
    expect(URL.createObjectURL).toHaveBeenCalled()
    await waitFor(() => expect(URL.revokeObjectURL).toHaveBeenCalled())

    fireEvent.click(screen.getByRole('button', { name: 'Server export' }))
    await waitFor(() => expect(vi.mocked(downloadAuthorized)).toHaveBeenCalledWith('/export/leaderboard?format=CSV', 'leaderboard.csv'))

    // XLSX always goes through the server (no client-side xlsx writer)
    fireEvent.change(screen.getByLabelText('Export format'), { target: { value: 'XLSX' } })
    fireEvent.click(screen.getByRole('button', { name: 'Download (server, Excel)' }))
    await waitFor(() => expect(vi.mocked(downloadAuthorized)).toHaveBeenCalledWith('/export/leaderboard?format=XLSX', 'leaderboard.xlsx'))
  })

  it('confirms, then deletes after the grace window and keeps the rest', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    vi.mocked(deleteLeaderboardEntry).mockResolvedValueOnce({ leaderboard: [entries[1], entries[2]], status: 'deleted' } as any)
    renderWithProvider(<LeaderboardTab />)
    await screen.findByText('alpha')
    await confirmRowDelete()
    // staged, not deleted yet
    expect(await screen.findByText('1 run pending deletion')).toBeInTheDocument()
    expect(vi.mocked(deleteLeaderboardEntry)).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /Delete now/ }))
    await waitFor(() => expect(vi.mocked(deleteLeaderboardEntry)).toHaveBeenCalledWith(1))
    await waitFor(() => expect(screen.queryByText('alpha')).not.toBeInTheDocument())
  })

  it('undoes a staged delete without calling the API', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    renderWithProvider(<LeaderboardTab />)
    await screen.findByText('alpha')
    await confirmRowDelete()
    await screen.findByText('1 run pending deletion')
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
    expect(screen.queryByText('1 run pending deletion')).not.toBeInTheDocument()
    expect(vi.mocked(deleteLeaderboardEntry)).not.toHaveBeenCalled()
  })

  it('surfaces load and delete failures', async () => {
    vi.mocked(loadLeaderboard).mockRejectedValueOnce(new Error('boom'))
    renderWithProvider(<LeaderboardTab />)
    expect(await screen.findByText('Failed to load leaderboard')).toBeInTheDocument()

    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    vi.mocked(deleteLeaderboardEntry).mockRejectedValueOnce(new Error('nope'))
    fireEvent.click(screen.getByRole('button', { name: 'Refresh leaderboard' }))
    await screen.findByText('alpha')
    await confirmRowDelete()
    fireEvent.click(await screen.findByRole('button', { name: /Delete now/ }))
    expect(await screen.findByText('Failed to delete entry')).toBeInTheDocument()
  })

  it('hands the run to History instead of racing a scroll timeout', async () => {
    function StateProbe() {
      const tab = useAppSelector(s => s.activeTab)
      const focus = useAppSelector(s => s.historyFocusRunId)
      return <span data-testid="probe">{tab}:{String(focus)}</span>
    }
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    renderWithProvider(<><LeaderboardTab /><StateProbe /></>)
    await screen.findByText('alpha')
    fireEvent.click(screen.getAllByRole('button', { name: 'View' })[0])
    expect(screen.getByTestId('probe')).toHaveTextContent('history:1')
  })
})

describe('buildModelTrend', () => {
  const runs = [
    { 'Run ID': 1, Model: 'm', Benchmark: 'AIME', Accuracy: '90%', Date: '2026-12-01 10:00', QuickTest: false },
    { 'Run ID': 2, Model: 'm', Benchmark: 'ARC', Accuracy: 60, Date: '2026-12-02 10:00', QuickTest: false },
    { 'Run ID': 3, Model: 'm', Benchmark: 'AIME', Accuracy: 75, Date: '2026-12-03 10:00', QuickTest: false },
    { 'Run ID': 4, Model: 'm', Benchmark: 'AIME', Accuracy: 10, Date: '2026-12-04 10:00', QuickTest: true },
    { 'Run ID': 5, Model: 'other', Benchmark: 'AIME', Accuracy: 50, Date: '2026-12-05 10:00', QuickTest: false },
  ] as any

  it('keeps one series per benchmark, drops quick tests and other models', () => {
    const { benchmarks, data } = buildModelTrend(runs, 'm', '', true)
    expect(benchmarks).toEqual(['AIME', 'ARC'])
    expect(data).toHaveLength(3)
    // chronological, each row carrying only its own benchmark value
    expect(data[0]).toMatchObject({ AIME: 90 })
    expect(data[1]).toMatchObject({ ARC: 60 })
    expect(data[2]).toMatchObject({ AIME: 75 })
    expect(data[2].ts).toBeGreaterThan(data[1].ts as number)
  })

  it('filters to one benchmark when selected', () => {
    const { benchmarks, data } = buildModelTrend(runs, 'm', 'AIME', true)
    expect(benchmarks).toEqual(['AIME'])
    expect(data.map(d => d.AIME)).toEqual([90, 75])
  })

  it('parses a space-separated date as local time', () => {
    expect(trendTime('2026-12-01 10:00')).toBe(new Date('2026-12-01T10:00').getTime())
    expect(trendTime('garbage')).toBe(0)
  })
})
