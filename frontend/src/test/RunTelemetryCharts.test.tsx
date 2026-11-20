import { render, screen, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { RunTelemetryCharts } from '@/components/RunTelemetryCharts'
import { getRunTelemetry } from '@/lib/api'

// Recharts needs measured layout (ResizeObserver + SVG) that jsdom cannot
// provide — stub the chart primitives and capture the mapped data payload.
vi.mock('recharts', () => ({
  LineChart: ({ data, children }: any) => <div data-testid="linechart">{JSON.stringify(data)}{children}</div>,
  Line: () => null,
  XAxis: () => null,
  YAxis: () => null,
  CartesianGrid: () => null,
  Tooltip: () => null,
  ResponsiveContainer: ({ children }: any) => <div>{children}</div>,
  ReferenceLine: () => null,
}))

vi.mock('@/lib/api', () => ({
  getRunTelemetry: vi.fn(),
}))

const populated = {
  run_id: 7,
  enabled: true,
  summary: {
    samples: 312, duration_s: 1560,
    avg_cpu_percent: 34.2, peak_cpu_percent: 81.0,
    avg_ram_mb: 12100, peak_ram_mb: 14880,
    avg_gpu_load: 88.1, peak_gpu_load: 100.0,
    peak_gpu_temp_c: 72.0, peak_vram_mb: 9140, peak_vram_percent: 95.2,
    vram_total_mb: 9600, tokens_total: 412300,
    tokens_per_gb_vram: 46.1, avg_tps_per_gb_vram: 3.4,
    gpu_name: 'Test GPU 9000',
  },
  series: {
    t: [0, 5, 10],
    cpu_percent: [30, 40, 50],
    ram_used_mb: [10000, 11000, 12000],
    ram_percent: [40, 45, 50],
    gpu_load: [70, 80, 90],
    gpu_temp_c: [60, 65, null],
    vram_used_mb: [4000, 5000, 6000],
    vram_percent: [40, 50, 60],
  },
} as any

describe('RunTelemetryCharts', () => {
  beforeEach(() => { vi.clearAllMocks() })

  it('shows the empty state for runs with no telemetry', async () => {
    ;(getRunTelemetry as any).mockResolvedValue({
      run_id: 8, enabled: true,
      summary: { samples: 0 },
      series: { t: [], cpu_percent: [], ram_used_mb: [], ram_percent: [], gpu_load: [], gpu_temp_c: [], vram_used_mb: [], vram_percent: [] },
    })
    render(<RunTelemetryCharts runId={8} />)
    expect(await screen.findByText('No telemetry recorded for this run.')).toBeInTheDocument()
  })

  it('renders peak chips and charts for populated telemetry', async () => {
    ;(getRunTelemetry as any).mockResolvedValue(populated)
    render(<RunTelemetryCharts runId={7} />)
    expect(await screen.findByText(/Peak VRAM/)).toBeInTheDocument()
    const charts = await screen.findAllByTestId('linechart')
    expect(charts.length).toBe(3)
    expect(JSON.parse(charts[0].textContent || '[]')[0]).toMatchObject({ t: 0, cpu: 30, ramPercent: 40 })
    expect(getRunTelemetry).toHaveBeenCalledWith(7)
  })

  it('shows the unavailable message when the fetch fails', async () => {
    ;(getRunTelemetry as any).mockRejectedValue(new Error('nope'))
    render(<RunTelemetryCharts runId={9} />)
    expect(await screen.findByText('Hardware telemetry unavailable for this run.')).toBeInTheDocument()
  })
})
