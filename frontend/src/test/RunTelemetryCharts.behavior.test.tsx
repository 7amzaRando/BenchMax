import { render, screen } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { RunTelemetryCharts } from '@/components/RunTelemetryCharts'
import { getRunTelemetry } from '@/lib/api'

// New behavioral tests live in their own module so the pre-existing
// RunTelemetryCharts.test.tsx (which asserts tickFormatter identity) stays
// byte-for-byte untouched. Here the stub *calls* the formatter and renders the
// resulting text, proving what the user actually sees on each axis/tooltip.
vi.mock('recharts', () => ({
  LineChart: ({ data, children }: any) => <div data-testid="linechart">{JSON.stringify(data)}{children}</div>,
  Line: () => null,
  XAxis: (props: any) => <div data-testid="xaxis">{props.tickFormatter?.(90)}</div>,
  YAxis: () => null,
  CartesianGrid: () => null,
  Tooltip: (props: any) => <div data-testid="tooltip">{props.labelFormatter?.(3660)}</div>,
  ResponsiveContainer: ({ children }: any) => <div>{children}</div>,
  ReferenceLine: () => null,
}))

vi.mock('@/lib/api', () => ({ getRunTelemetry: vi.fn() }))

const telemetry = {
  run_id: 7, enabled: true,
  summary: {
    samples: 312, duration_s: 1560, avg_cpu_percent: 34.2, peak_cpu_percent: 81,
    avg_ram_mb: 12100, peak_ram_mb: 14880, avg_gpu_load: 88.1, peak_gpu_load: 100,
    peak_gpu_temp_c: 72, peak_vram_mb: 9140, peak_vram_percent: 95.2,
    vram_total_mb: 9600, tokens_total: 412300, tokens_per_gb_vram: 46.1,
    avg_tps_per_gb_vram: 3.4, gpu_name: 'Test GPU 9000',
  },
  series: {
    t: [0, 5, 10], cpu_percent: [30, 40, 50], ram_used_mb: [10000, 11000, 12000],
    ram_percent: [40, 45, 50], gpu_load: [70, 80, 90], gpu_temp_c: [60, 65, null],
    vram_used_mb: [4000, 5000, 6000], vram_percent: [40, 50, 60],
  },
} as any

describe('RunTelemetryCharts rendered formatting', () => {
  beforeEach(() => { vi.clearAllMocks() })

  it('renders elapsed axis labels a human can read, not raw seconds', async () => {
    vi.mocked(getRunTelemetry).mockResolvedValue(telemetry)
    render(<RunTelemetryCharts runId={7} />)
    expect(await screen.findAllByTestId('linechart')).toHaveLength(3)
    for (const axis of await screen.findAllByTestId('xaxis')) expect(axis).toHaveTextContent('1.5m')
    for (const tip of await screen.findAllByTestId('tooltip')) expect(tip).toHaveTextContent('1.0h')
    expect(screen.getByText(/312 samples over 26\.0m/)).toBeInTheDocument()
  })
})
