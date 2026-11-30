import { useEffect } from 'react'
import { act, render, screen, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import HardwareTab from '@/pages/HardwareTab'
import { BenchMaxProvider, useApp } from '@/lib/context'
import { getTelemetry } from '@/lib/api'

vi.mock('@/lib/api', () => ({
  getTelemetry: vi.fn(() => Promise.resolve({
    cpu_percent: 12.3, ram_used_gb: 8.1, ram_total_gb: 31.9, ram_percent: 25.4,
    gpu_available: true, gpu_name: 'AMD Radeon RX 7600 XT', gpu_load: 14.2, vram_total_mb: 16384, vram_used_mb: 4096, vram_percent: 25.0,
  })),
}))

function renderWithProvider(ui: React.ReactElement) { return render(<BenchMaxProvider>{ui}</BenchMaxProvider>) }

/** Mount the tab only once SSE is active — otherwise the first render starts
 *  the REST fetch before the dispatch lands (effects run child-first). */
function SseBoot() {
  const { state, dispatch } = useApp()
  useEffect(() => { dispatch({ type: 'SET_SSE_ACTIVE', payload: true }) }, [dispatch])
  return state.sseActive ? <HardwareTab /> : <span>warming</span>
}

describe('HardwareTab', () => {
  beforeEach(() => { vi.mocked(getTelemetry).mockClear() })

  it('does not call getTelemetry while the SSE stream feeds hardware history', async () => {
    vi.useFakeTimers()
    try {
      render(<BenchMaxProvider><SseBoot /></BenchMaxProvider>)
      await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
      expect(vi.mocked(getTelemetry)).not.toHaveBeenCalled()
    } finally { vi.useRealTimers() }
  })

  it('still shows current REST values when SSE is inactive', async () => {
    renderWithProvider(<HardwareTab />)
    expect(vi.mocked(getTelemetry)).toHaveBeenCalled()
    await waitFor(() => expect(screen.getAllByText('12.3').length).toBeGreaterThan(0))
  })

  it('renders the header', () => {
    renderWithProvider(<HardwareTab />)
    expect(screen.getByText('Real-time host telemetry')).toBeInTheDocument()
  })
  it('renders metric cards', () => {
    renderWithProvider(<HardwareTab />)
    expect(screen.getByText('CPU')).toBeInTheDocument()
    expect(screen.getByText('System RAM')).toBeInTheDocument()
    expect(screen.getByText('GPU')).toBeInTheDocument()
    expect(screen.getByText('VRAM')).toBeInTheDocument()
  })
  it('renders pause button', () => {
    renderWithProvider(<HardwareTab />)
    expect(screen.getByText('Pause')).toBeInTheDocument()
  })
  it('shows chart sections', () => {
    renderWithProvider(<HardwareTab />)
    expect(screen.getByText('CPU usage')).toBeInTheDocument()
    expect(screen.getByText('RAM usage')).toBeInTheDocument()
    expect(screen.getByText('GPU load')).toBeInTheDocument()
    expect(screen.getByText('VRAM usage')).toBeInTheDocument()
  })
})
