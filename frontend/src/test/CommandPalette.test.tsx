import { render, screen, fireEvent } from '@testing-library/react'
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

describe('CommandPalette', () => {
  beforeEach(() => {
    localStorage.clear()
    // The first-run welcome dialog would overlap every query — dismiss it.
    localStorage.setItem('benchmax-welcome-dismissed', '1')
  })

  it('opens on Ctrl+K and lists the commands', () => {
    render(<App />)
    expect(screen.queryByRole('dialog', { name: 'Command palette' })).not.toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'k', ctrlKey: true })
    expect(screen.getByRole('dialog', { name: 'Command palette' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: /Go to Run/ })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: /Theme: Obsidian/ })).toBeInTheDocument()
  })

  it('opens on Ctrl+K with an uppercase K too', () => {
    render(<App />)
    fireEvent.keyDown(document, { key: 'K', ctrlKey: true })
    expect(screen.getByRole('dialog', { name: 'Command palette' })).toBeInTheDocument()
  })

  it('opens on Cmd+K (Mac metaKey) as well as Ctrl+P', () => {
    render(<App />)
    fireEvent.keyDown(document, { key: 'k', metaKey: true })
    expect(screen.getByRole('dialog', { name: 'Command palette' })).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog', { name: 'Command palette' })).not.toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'p', ctrlKey: true })
    expect(screen.getByRole('dialog', { name: 'Command palette' })).toBeInTheDocument()
  })

  it('filters the command list as you type', () => {
    render(<App />)
    fireEvent.keyDown(document, { key: 'k', ctrlKey: true })
    fireEvent.change(screen.getByLabelText('Command'), { target: { value: 'theme' } })
    expect(screen.getByRole('option', { name: /Theme: Dark/ })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: /Go to Run/ })).not.toBeInTheDocument()
  })

  it('Escape closes the palette', () => {
    render(<App />)
    fireEvent.keyDown(document, { key: 'k', ctrlKey: true })
    expect(screen.getByRole('dialog', { name: 'Command palette' })).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog', { name: 'Command palette' })).not.toBeInTheDocument()
  })

  it('Enter runs the selected command and switches tabs', () => {
    render(<App />)
    fireEvent.keyDown(document, { key: 'k', ctrlKey: true })
    fireEvent.change(screen.getByLabelText('Command'), { target: { value: 'Leaderboard' } })
    fireEvent.keyDown(document, { key: 'Enter' })
    expect(screen.queryByRole('dialog', { name: 'Command palette' })).not.toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1, name: 'Leaderboard' })).toBeInTheDocument()
  })
})
