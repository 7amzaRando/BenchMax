import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, ReferenceLine,
} from 'recharts'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { LoadingState } from '@/components/ui/loading-state'
import * as api from '@/lib/api'

interface ChartRow {
  t: number
  cpu?: number
  ramPercent?: number
  ramUsedMb?: number
  gpuLoad?: number
  gpuTempC?: number | null
  vramUsedMb?: number
  vramPercent?: number
}

const fmtGB = (mb: number | null | undefined) =>
  mb == null ? 'n/a' : `${(mb / 1024).toFixed(1)} GB`

/** Recharts defaults to a white tooltip box; match the active theme explicitly. */
const TOOLTIP_STYLE = {
  contentStyle: {
    background: 'var(--card-bg)',
    border: '1px solid var(--border-color)',
    borderRadius: 10,
    fontSize: 12,
    color: 'var(--foreground)',
  },
  labelStyle: { color: 'var(--muted-fg)' },
}

/** Presentation only — the chart data stays numeric seconds (`dataKey="t"`). */
export function formatElapsed(seconds: number): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '—'
  if (seconds < 60) return `${Math.floor(seconds)}s`
  if (seconds < 3600) return `${(seconds / 60).toFixed(1)}m`
  if (seconds < 86400) return `${(seconds / 3600).toFixed(1)}h`
  return `${(seconds / 86400).toFixed(1)}d`
}

/** Recharts v3 hands tooltip labels over as ReactNode; our `t` values are numbers.
 *  Forwarding the value unchanged keeps the rendered text identical to v2. */
const formatElapsedTooltipLabel = (label: ReactNode): string => formatElapsed(label as number)

export function RunTelemetryCharts({ runId }: { runId: number }) {
  const [telemetry, setTelemetry] = useState<api.RunTelemetry | null>(null)
  const [error, setError] = useState(false)
  const fetchIdRef = useRef(0)

  useEffect(() => {
    const id = ++fetchIdRef.current
    setTelemetry(null)
    setError(false)
    api.getRunTelemetry(runId)
      .then(d => { if (fetchIdRef.current === id) setTelemetry(d) })
      .catch(() => { if (fetchIdRef.current === id) setError(true) })
    return () => { fetchIdRef.current += 1 }
  }, [runId])

  const samples = telemetry?.summary.samples ?? 0

  const rows = useMemo(() => {
    if (!telemetry) return []
    const s = telemetry.series
    return s.t.map((t, i) => ({
      t,
      cpu: s.cpu_percent[i],
      ramPercent: s.ram_percent[i],
      ramUsedMb: s.ram_used_mb[i],
      gpuLoad: s.gpu_load[i],
      gpuTempC: s.gpu_temp_c[i],
      vramUsedMb: s.vram_used_mb[i],
      vramPercent: s.vram_percent[i],
    }))
  }, [telemetry])

  if (error) {
    return <div className="text-xs text-muted-foreground py-2">Hardware telemetry unavailable for this run.</div>
  }
  if (!telemetry) {
    return <LoadingState label="Loading hardware telemetry…" className="py-2" />
  }
  if (samples === 0) {
    return <div className="text-xs text-muted-foreground py-2">No telemetry recorded for this run.</div>
  }

  const summary = telemetry.summary
  const chips: Array<[string, string]> = [
    ['Peak VRAM', fmtGB(summary.peak_vram_mb)],
    ['Peak GPU', summary.peak_gpu_temp_c != null ? `${summary.peak_gpu_temp_c.toFixed(0)} °C` : 'n/a'],
    ['Peak CPU', `${summary.peak_cpu_percent.toFixed(0)}%`],
    ['Peak GPU load', `${summary.peak_gpu_load.toFixed(0)}%`],
  ]
  if (summary.tokens_per_gb_vram != null) chips.push(['Tokens/GB', summary.tokens_per_gb_vram.toFixed(2)])
  if (summary.avg_tps_per_gb_vram != null) chips.push(['TPS/GB', summary.avg_tps_per_gb_vram.toFixed(2)])

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <span className="text-[11px] text-muted-foreground self-center">
          {samples} samples over {formatElapsed(summary.duration_s)}{summary.gpu_name ? ` · ${summary.gpu_name}` : ''}
        </span>
        {chips.map(([label, value]) => (
          <span key={label} className="inline-flex items-center gap-1 rounded-md border border-border bg-muted/40 px-2 py-1 text-[11px] font-mono text-foreground">
            <span className="text-muted-foreground">{label}</span>{value}
          </span>
        ))}
      </div>
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <Card>
          <CardHeader className="pb-2"><CardTitle className="text-sm">CPU / RAM</CardTitle></CardHeader>
          <CardContent className="h-40" role="img" aria-label="CPU and RAM utilization over the run">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={rows}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                <XAxis dataKey="t" stroke="var(--chart-axis)" fontSize={10} tickFormatter={formatElapsed} />
                <YAxis stroke="var(--chart-axis)" fontSize={10} domain={[0, 100]} />
                <Tooltip {...TOOLTIP_STYLE} labelFormatter={formatElapsedTooltipLabel} />
                <Line type="monotone" dataKey="cpu" name="CPU %" stroke="var(--chart-tps)" dot={false} isAnimationActive={false} strokeWidth={1.5} />
                <Line type="monotone" dataKey="ramPercent" name="RAM %" stroke="var(--chart-ttft)" dot={false} isAnimationActive={false} strokeWidth={1.5} />
              </LineChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2"><CardTitle className="text-sm">GPU load</CardTitle></CardHeader>
          <CardContent className="h-40" role="img" aria-label="GPU load over the run">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={rows}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                <XAxis dataKey="t" stroke="var(--chart-axis)" fontSize={10} tickFormatter={formatElapsed} />
                <YAxis stroke="var(--chart-axis)" fontSize={10} domain={[0, 100]} />
                <Tooltip {...TOOLTIP_STYLE} labelFormatter={formatElapsedTooltipLabel} />
                <Line type="monotone" dataKey="gpuLoad" name="GPU load %" stroke="var(--chart-tps)" dot={false} isAnimationActive={false} strokeWidth={1.5} />
                <Line type="monotone" dataKey="gpuTempC" name="GPU temp °C" stroke="var(--chart-ttft)" dot={false} isAnimationActive={false} strokeWidth={1.5} connectNulls />
              </LineChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2"><CardTitle className="text-sm">VRAM</CardTitle></CardHeader>
          <CardContent className="h-40" role="img" aria-label="VRAM usage over the run">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={rows}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                <XAxis dataKey="t" stroke="var(--chart-axis)" fontSize={10} tickFormatter={formatElapsed} />
                <YAxis stroke="var(--chart-axis)" fontSize={10} />
                <Tooltip {...TOOLTIP_STYLE} labelFormatter={formatElapsedTooltipLabel} />
                {summary.vram_total_mb != null && (
                  <ReferenceLine y={summary.vram_total_mb} stroke="var(--chart-accuracy)" strokeDasharray="4 4" />
                )}
                <Line type="monotone" dataKey="vramUsedMb" name="VRAM used (MB)" stroke="var(--chart-tps)" dot={false} isAnimationActive={false} strokeWidth={1.5} />
              </LineChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
