import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, beforeAll } from 'vitest'
import LeaderboardTab from '@/pages/LeaderboardTab'
import { BenchMaxProvider } from '@/lib/context'
import { loadLeaderboard, deleteLeaderboardEntry, downloadAuthorized } from '@/lib/api'

vi.mock('@/lib/api', () => ({
  loadLeaderboard: vi.fn(() => Promise.resolve({ leaderboard: [] })),
  deleteLeaderboardEntry: vi.fn(() => Promise.resolve({ leaderboard: [], status: 'deleted' })),
  downloadAuthorized: vi.fn(() => Promise.resolve()),
}))

const entries = [
  { 'Run ID': 1, Model: 'alpha', Benchmark: 'AIME', Accuracy: 90, 'Avg TPS': 10, 'Avg TTFT': 0.1, Passed: '9/10', Tokens: 100, Date: '2026-12-01', QuickTest: false },
  { 'Run ID': 2, Model: 'beta', Benchmark: 'ARC', Accuracy: 60, 'Avg TPS': 20, 'Avg TTFT': 0.2, Passed: '6/10', Tokens: 200, Date: '2026-12-02', QuickTest: true },
  { 'Run ID': 3, Model: 'gamma', Benchmark: 'AIME', Accuracy: 75, 'Avg TPS': 15, 'Avg TTFT': 0.15, Passed: '7.5/10', Tokens: 150, Date: '2026-12-03', QuickTest: false },
] as any

function renderWithProvider(ui: React.ReactElement) { return render(<BenchMaxProvider>{ui}</BenchMaxProvider>) }

function firstDataRow() {
  // rows[0] is the header row
  return screen.getAllByRole('row')[1]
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
    fireEvent.click(screen.getByRole('columnheader', { name: /Model/ }))
    expect(firstDataRow()).toHaveTextContent('gamma')
    fireEvent.click(screen.getByRole('columnheader', { name: /Model/ }))
    expect(firstDataRow()).toHaveTextContent('alpha')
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
    expect(screen.getByText('Need at least 2 runs for a trend.')).toBeInTheDocument()

    fireEvent.change(selects[2], { target: { value: 'AIME' } })
    fireEvent.change(selects[1], { target: { value: '' } })
    expect(screen.getByRole('img', { name: /Average accuracy per model for AIME/ })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Hide trend' }))
    expect(screen.queryByText('Performance trend')).not.toBeInTheDocument()
  })

  it('exports browser-side and server-side in the selected format', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    renderWithProvider(<LeaderboardTab />)
    await screen.findByText('alpha')

    fireEvent.click(screen.getByRole('button', { name: 'Download (browser-side)' }))
    expect(URL.createObjectURL).toHaveBeenCalled()
    expect(URL.revokeObjectURL).toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Server export' }))
    await waitFor(() => expect(vi.mocked(downloadAuthorized)).toHaveBeenCalledWith('/export/leaderboard?format=CSV', 'leaderboard.csv'))

    // XLSX always goes through the server (no client-side xlsx writer)
    fireEvent.change(screen.getByLabelText('Export format'), { target: { value: 'XLSX' } })
    fireEvent.click(screen.getByRole('button', { name: 'Download (browser-side)' }))
    await waitFor(() => expect(vi.mocked(downloadAuthorized)).toHaveBeenCalledWith('/export/leaderboard?format=XLSX', 'leaderboard.xlsx'))
  })

  it('deletes an entry and keeps the rest', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    vi.mocked(deleteLeaderboardEntry).mockResolvedValueOnce({ leaderboard: [entries[1], entries[2]], status: 'deleted' } as any)
    renderWithProvider(<LeaderboardTab />)
    await screen.findByText('alpha')
    fireEvent.click(screen.getAllByRole('button', { name: 'Delete' })[0])
    await waitFor(() => expect(vi.mocked(deleteLeaderboardEntry)).toHaveBeenCalledWith(1))
    await waitFor(() => expect(screen.queryByText('alpha')).not.toBeInTheDocument())
  })

  it('surfaces load and delete failures', async () => {
    vi.mocked(loadLeaderboard).mockRejectedValueOnce(new Error('boom'))
    renderWithProvider(<LeaderboardTab />)
    expect(await screen.findByText('Failed to load leaderboard')).toBeInTheDocument()

    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    vi.mocked(deleteLeaderboardEntry).mockRejectedValueOnce(new Error('nope'))
    fireEvent.click(screen.getByRole('button', { name: 'Refresh leaderboard' }))
    await screen.findByText('alpha')
    fireEvent.click(screen.getAllByRole('button', { name: 'Delete' })[0])
    expect(await screen.findByText('Failed to delete entry')).toBeInTheDocument()
  })

  it('views a run in History', async () => {
    vi.mocked(loadLeaderboard).mockResolvedValueOnce({ leaderboard: entries })
    renderWithProvider(<LeaderboardTab />)
    await screen.findByText('alpha')
    expect(() => fireEvent.click(screen.getAllByRole('button', { name: 'View' })[0])).not.toThrow()
  })
})
