import { render, screen } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { RunTelemetryCharts, formatElapsed } from '@/components/RunTelemetryCharts'
import { getRunTelemetry } from '@/lib/api'

const { xAxisProps, tooltipProps } = vi.hoisted(() => ({
  xAxisProps: [] as any[],
  tooltipProps: [] as any[],
}))

// Recharts needs measured layout (ResizeObserver + SVG) that jsdom cannot
// provide — stub the chart primitives and capture the mapped data payload.
vi.mock('recharts', () => ({
  LineChart: ({ data, children }: any) => <div data-testid="linechart">{JSON.stringify(data)}{children}</div>,
  Line: () => null,
  XAxis: (props: any) => { xAxisProps.push(props); return null },
  YAxis: () => null,
  CartesianGrid: () => null,
  Tooltip: (props: any) => { tooltipProps.push(props); return null },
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
  beforeEach(() => {
    vi.clearAllMocks()
    xAxisProps.length = 0
    tooltipProps.length = 0
  })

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

  it('themes every tooltip instead of Recharts\' white default', async () => {
    ;(getRunTelemetry as any).mockResolvedValue(populated)
    render(<RunTelemetryCharts runId={7} />)
    await screen.findAllByTestId('linechart')
    expect(tooltipProps).toHaveLength(3)
    tooltipProps.forEach(props => {
      expect(props.contentStyle).toMatchObject({
        background: 'var(--card-bg)',
        border: '1px solid var(--border-color)',
        color: 'var(--foreground)',
      })
      expect(props.labelStyle).toMatchObject({ color: 'var(--muted-fg)' })
    })
  })

  it('shows the unavailable message when the fetch fails', async () => {
    ;(getRunTelemetry as any).mockRejectedValue(new Error('nope'))
    render(<RunTelemetryCharts runId={9} />)
    expect(await screen.findByText('Hardware telemetry unavailable for this run.')).toBeInTheDocument()
  })

  it('titles the middle chart GPU load and keeps the temperature chip', async () => {
    ;(getRunTelemetry as any).mockResolvedValue(populated)
    render(<RunTelemetryCharts runId={7} />)
    expect(await screen.findByText('GPU load')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'GPU load over the run' })).toBeInTheDocument()
    expect(screen.queryByText('GPU load / temperature')).not.toBeInTheDocument()
    expect(screen.getByText('Peak GPU')).toBeInTheDocument()
  })

  it('uses the elapsed formatter for every chart axis, tooltip and the summary', async () => {
    ;(getRunTelemetry as any).mockResolvedValue(populated)
    render(<RunTelemetryCharts runId={7} />)
    await screen.findAllByTestId('linechart')
    expect(xAxisProps).toHaveLength(3)
    expect(tooltipProps).toHaveLength(3)
    xAxisProps.forEach(props => {
      expect(props.dataKey).toBe('t')
      expect(props.tickFormatter).toBe(formatElapsed)
      expect(props.tickFormatter(1560)).toBe('26.0m')
    })
    tooltipProps.forEach(props => {
      // Recharts v3 passes ReactNode labels; the thin adapter must render the
      // same text as formatElapsed for the chart's numeric `t` values.
      expect(props.labelFormatter(1560)).toBe(formatElapsed(1560))
      expect(props.labelFormatter(1560)).toBe('26.0m')
    })
    expect(screen.getByText(/312 samples over 26\.0m/)).toBeInTheDocument()
  })
})

describe('formatElapsed', () => {
  it('shows seconds below one minute', () => {
    expect(formatElapsed(0)).toBe('0s')
    expect(formatElapsed(42)).toBe('42s')
    expect(formatElapsed(59.9)).toBe('59s')
  })

  it('shows minutes below one hour', () => {
    expect(formatElapsed(60)).toBe('1.0m')
    expect(formatElapsed(330)).toBe('5.5m')
    expect(formatElapsed(3599)).toBe('60.0m')
  })

  it('shows hours below one day', () => {
    expect(formatElapsed(3600)).toBe('1.0h')
    expect(formatElapsed(8280)).toBe('2.3h')
    expect(formatElapsed(86399)).toBe('24.0h')
  })

  it('shows days at and above one day', () => {
    expect(formatElapsed(86400)).toBe('1.0d')
    expect(formatElapsed(104400)).toBe('1.2d')
  })

  it('handles invalid input safely', () => {
    expect(formatElapsed(NaN)).toBe('—')
    expect(formatElapsed(Infinity)).toBe('—')
    expect(formatElapsed(-Infinity)).toBe('—')
    expect(formatElapsed(-5)).toBe('—')
    expect(formatElapsed(null as any)).toBe('—')
    expect(formatElapsed(undefined as any)).toBe('—')
  })
})
