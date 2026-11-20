import { render, screen } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import App from '@/App'

vi.mock('@/lib/api', () => {
  const fn = <T,>(v: T) => () => Promise.resolve(v)
  return {
    connectLMStudio: fn({ status: '🟢 Connected', models: [], choices: [], selected: null, metadata: {} }),
    health: fn({ status: 'ok' }),
    getHfToken: fn({ token: '' }),
    setHfToken: fn({ status: 'ok' }),
    poll: fn({
      telemetry: { cpu_percent: 0, ram_used_gb: 0, ram_total_gb: 0, ram_percent: 0, gpu_available: false, gpu_name: null, gpu_load: 0, vram_total_mb: 0, vram_used_mb: 0, vram_percent: 0 },
      run_progress: { progress: 0, status_md: 'IDLE', active_task: '', avg_tps: '0', avg_ttft: '0', accuracy: '0%', token_stats: '0 | 0 | 0' },
      batch_progress: { progress: 0, status_md: '', eta: '', summary: [], batch_id: '', completed: 0, total: 0, current_benchmark: '' },
      active_runs: [],
    }),
    getTelemetry: fn({ cpu_percent: 0, ram_used_gb: 0, ram_total_gb: 0, ram_percent: 0, gpu_available: false, gpu_name: null, gpu_load: 0, vram_total_mb: 0, vram_used_mb: 0, vram_percent: 0 }),
    loadHistory: fn({ runs: [] }),
    loadLeaderboard: fn({ leaderboard: [] }),
    getBenchmarks: fn({ benchmarks: [] }),
    getLeaderboardSettings: fn({ api_key: '' }),
    scanDatasets: fn({ datasets: [] }),
  }
})

describe('App', () => {
  beforeEach(() => { localStorage.clear() })

  it('renders the header', () => {
    render(<App />)
    expect(screen.getAllByText('BenchMax').length).toBeGreaterThan(0)
  })

  it('renders all nav items', () => {
    render(<App />)
    // The desktop rail exposes the six sections as icon buttons with accessible names.
    for (const name of ['Connection', 'Run', 'Hardware', 'History', 'Leaderboard', 'Settings']) {
      expect(screen.getByRole('button', { name })).toBeInTheDocument()
    }
  })

  it('does not render a dark/light theme toggle (theme picked in Settings)', () => {
    render(<App />)
    expect(screen.queryByLabelText('Toggle theme')).not.toBeInTheDocument()
  })
})
