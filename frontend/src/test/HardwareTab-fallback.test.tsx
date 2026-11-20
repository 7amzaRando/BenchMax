import { render, screen, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useEffect } from 'react'
import HardwareTab from '@/pages/HardwareTab'
import { BenchMaxProvider, useApp } from '@/lib/context'

// Telemetry fetch always fails → `current` stays null and the component must
// fall back to the pseudo-TelemetryData built from hardwareHistory.
vi.mock('@/lib/api', () => ({
  getTelemetry: vi.fn(() => Promise.reject(new Error('backend down'))),
}))

const SEED = [
  { t: 0, cpu: 10, ram: 20, gpu: 0, vram: 0 },
  { t: 1, cpu: 42.5, ram: 55.25, gpu: 0, vram: 0 },
]

function Boot() {
  const { dispatch } = useApp()
  useEffect(() => {
    dispatch({ type: 'SET_HARDWARE_HISTORY', payload: SEED })
  }, [dispatch])
  return <HardwareTab />
}

describe('HardwareTab pseudo-TelemetryData fallback (history exists, current is null)', () => {
  beforeEach(() => { localStorage.clear() })

  it('renders without throwing and shows values from the last history point', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    render(<BenchMaxProvider><Boot /></BenchMaxProvider>)
    // Seeded cpu 42.5 must surface via the fallback object (current?.cpu_percent).
    await waitFor(() => expect(screen.getAllByText('42.5').length).toBeGreaterThanOrEqual(1))
    // History points render samples count.
    expect(screen.getByText(/2 samples/)).toBeInTheDocument()
    // GPU was 0 in every tick → gpu_available false → N/A, not a crash.
    expect(screen.getAllByText('N/A').length).toBeGreaterThanOrEqual(1)
    warn.mockRestore()
  })
})
