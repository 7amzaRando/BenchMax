import { useState, useEffect, useMemo } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { getTelemetry, type TelemetryData } from '@/lib/api'
import { useAppDispatch, useAppSelector } from '@/lib/context'
import { AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer } from 'recharts'
import ChartEmpty from '@/components/ui/chart-empty'

/** A compact history tick carries percentages, not absolute GB/MB readings.
 *  Missing fields stay absent here — the cards render "—" for them instead of
 *  inventing a 0.0 measurement while the richer REST payload is pending. */
type CurrentMetrics = Partial<Pick<TelemetryData,
  'cpu_percent' | 'ram_percent' | 'ram_used_gb' | 'ram_total_gb' |
  'gpu_available' | 'gpu_name' | 'gpu_load' | 'vram_used_mb' | 'vram_total_mb' | 'vram_percent'>>

function MetricChart({ title, data, dataKey, color, unit, desc }: { title: string; data: { t: number; [k: string]: number }[]; dataKey?: string; color?: string; unit?: string; desc?: string }) {
  const c = color || 'var(--chart-cpu)'
  const key = dataKey || 'v'
  const gid = `g-${title.replace(/\W/g,'')}`
  // One pass over the series per render (instead of two map + spread passes)
  // and only when the memoized series actually changes.
  const stats = useMemo(() => {
    if (!data.length) return { latest: 0, max: 0, min: 0 }
    let max = data[0][key], min = data[0][key]
    for (const point of data) {
      const v = point[key]
      if (v > max) max = v
      if (v < min) min = v
    }
    return { latest: data[data.length - 1][key], max, min }
  }, [data, key])
  const { latest, max, min } = stats
  return (
    <div className="rounded-xl border bg-card p-4 overflow-hidden relative">
      <div className="absolute inset-0 opacity-[0.06] pointer-events-none" style={{ background: `radial-gradient(520px 200px at 85% 0%, ${c}, transparent 60%)` }} />
      <div className="relative flex items-start justify-between gap-3">
        <div>
          <div className="text-xs font-semibold tracking-wide">{title}</div>
          {desc && <div className="text-[11px] text-muted-foreground mt-0.5">{desc}</div>}
          <div className="text-[22px] font-display font-semibold tracking-tight leading-none mt-2" style={{ color: c }}>{latest.toFixed(1)}<span className="text-[13px] font-medium text-muted-foreground ml-1">{unit}</span></div>
        </div>
        <div className="text-right text-[11px] font-mono leading-none space-y-1 text-muted-foreground">
          <div>max {max.toFixed(0)}{unit}</div>
          <div>min {min.toFixed(0)}{unit}</div>
        </div>
      </div>
      <div className="mt-3 -mx-1" role="img" aria-label={`${title} over time`}>
        {data.length === 0 ? (
          <ChartEmpty message="Waiting for the first sample…" className="h-[96px] py-1" />
        ) : (
        <ResponsiveContainer width="100%" height={96}>
          <AreaChart data={data} margin={{ top: 4, right: 0, left: 0, bottom: 0 }}>
            <defs>
              <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={c} stopOpacity={0.28} />
                <stop offset="100%" stopColor={c} stopOpacity={0} />
              </linearGradient>
            </defs>
            <XAxis dataKey="t" hide />
            <YAxis hide domain={[0,100]} />
            <Tooltip
              contentStyle={{ background: 'var(--card-bg)', border: '1px solid var(--border-color)', borderRadius: 10, fontSize: 12 }}
              formatter={(v)=>[`${(v as number).toFixed(1)}${unit||''}`, title]}
              labelFormatter={()=>''}
            />
            <Area type="monotone" dataKey={key} stroke={c} strokeWidth={2} fill={`url(#${gid})`} isAnimationActive={false} dot={false} activeDot={{ r: 3, fill: c, strokeWidth: 0 }} />
          </AreaChart>
        </ResponsiveContainer>
        )}
      </div>
    </div>
  )
}

export default function HardwareTab() {
  const dispatch = useAppDispatch()
  const history = useAppSelector(s => s.hardwareHistory)
  const tick = useAppSelector(s => s.hardwareTick)
  const sseActive = useAppSelector(s => s.sseActive)
  const telemetryPaused = useAppSelector(s => s.telemetryPaused)
  const [restCurrent, setRestCurrent] = useState<TelemetryData | null>(null)

  // REST-only mode: `useHardwarePolling` feeds history, but this fetch keeps the
  // richer current-value fields (GPU name, VRAM MB). While SSE is live the
  // stream tick already feeds hardwareHistory — a second HTTP poller here would
  // double every chart point and race the authoritative stream data.
  useEffect(() => {
    if (sseActive || telemetryPaused) return
    let cancelled = false
    async function fetchCurrent() {
      try {
        const t = await getTelemetry()
        if (!cancelled) setRestCurrent(t)
      } catch (err) {
        console.warn('Hardware telemetry poll failed:', err)
      }
    }
    fetchCurrent(); const id = setInterval(fetchCurrent, 3000)
    return () => { cancelled = true; clearInterval(id) }
  }, [sseActive, telemetryPaused])

  // Current cards follow the last history tick on every render — never frozen
  // into state on the first tick (SSE ticks would otherwise stop updating them).
  const lastTick = history.length ? history[history.length - 1] : undefined
  const historyCurrent: CurrentMetrics | null = useMemo(() => lastTick ? {
    cpu_percent: lastTick.cpu, ram_percent: lastTick.ram,
    gpu_available: lastTick.gpu > 0 || lastTick.vram > 0,
    gpu_load: lastTick.gpu, vram_percent: lastTick.vram,
  } : null, [lastTick])
  const current: CurrentMetrics | null = sseActive ? historyCurrent : (restCurrent ?? historyCurrent)

  // Chart series are derived once per history change, not on every tick render.
  const series = useMemo(() => {
    const recent = history.slice(-80)
    return {
      cpu: recent,
      ram: recent.map(p => ({ t: p.t, v: p.ram })),
      gpu: recent.map(p => ({ t: p.t, v: p.gpu })),
      vram: recent.map(p => ({ t: p.t, v: p.vram })),
    }
  }, [history])

  const gpuAvail = current?.gpu_available
  const paused = telemetryPaused

  return (
    <div className="space-y-5 max-w-[1680px] w-full">
      <div className="rounded-xl border bg-card p-4 flex flex-wrap items-center gap-3">
        <div>
          <h2 className="text-sm font-semibold tracking-tight">Real-time host telemetry</h2>
          <p className="text-xs text-muted-foreground mt-0.5">Live metrics · updates every 3s · {history.length} samples</p>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <Badge variant={paused ? 'warning' : 'success'} className="gap-1.5">
            <span className={`w-1.5 h-1.5 rounded-full ${paused ? 'bg-amber-500' : 'bg-emerald-500 animate-pulse'}`} />
            {paused ? 'Paused' : 'Live'}
          </Badge>
          <Button variant={paused ? 'default' : 'outline'} size="sm" onClick={()=>dispatch({ type:'SET_TELEMETRY_PAUSED', payload: !paused })}>
            {paused ? 'Resume' : 'Pause'}
          </Button>
          <Button variant="ghost" size="sm" onClick={()=>dispatch({ type:'SET_HARDWARE_HISTORY', payload: [] })} title="Clear history">Clear</Button>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <Card>
          <CardHeader className="pb-2"><CardTitle className="text-xs flex items-center gap-2"><span className={`w-2 h-2 rounded-full ${paused ? 'bg-zinc-400' : 'bg-emerald-500 animate-pulse'}`} /> CPU</CardTitle></CardHeader>
          <CardContent>
            <div className="text-[22px] font-display font-semibold tracking-tight leading-none">{current?.cpu_percent?.toFixed(1) ?? '—'}<span className="text-sm font-medium text-muted-foreground">%</span></div>
            <div className="text-xs text-muted-foreground mt-1">Tick #{tick} · {paused ? 'paused' : 'updating'}</div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2"><CardTitle className="text-xs">System RAM</CardTitle></CardHeader>
          <CardContent>
            <div className="text-[18px] font-display font-semibold tracking-tight leading-none">{current?.ram_used_gb != null && current.ram_total_gb != null ? `${current.ram_used_gb.toFixed(1)} / ${current.ram_total_gb.toFixed(1)} GB` : '—'}</div>
            <div className="text-xs text-muted-foreground mt-1">{current?.ram_percent?.toFixed(1) ?? '—'}% used</div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2"><CardTitle className="text-xs">GPU</CardTitle></CardHeader>
          <CardContent>
            <div className="text-[22px] font-display font-semibold tracking-tight leading-none">{gpuAvail ? (current?.gpu_load != null ? `${current.gpu_load.toFixed(1)}%` : '—') : 'N/A'}</div>
            <div className="text-xs text-muted-foreground truncate mt-1">{gpuAvail ? (current?.gpu_name || 'GPU detected') : 'No GPU — CPU/MPS fallback'}</div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2"><CardTitle className="text-xs">VRAM</CardTitle></CardHeader>
          <CardContent>
            <div className="text-[18px] font-display font-semibold tracking-tight leading-none">{gpuAvail ? (current?.vram_used_mb != null && current.vram_total_mb != null ? `${current.vram_used_mb.toFixed(0)} / ${current.vram_total_mb.toFixed(0)} MB` : '—') : 'N/A'}</div>
            <div className="text-xs text-muted-foreground mt-1">{gpuAvail ? (current?.vram_percent != null ? `${current.vram_percent.toFixed(1)}% used` : '—') : '—'}</div>
          </CardContent>
        </Card>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <MetricChart title="CPU usage" data={series.cpu} dataKey="cpu" color="var(--chart-cpu)" unit="%" />
        <MetricChart title="RAM usage" data={series.ram} color="var(--chart-ram)" unit="%" />
        <MetricChart title="GPU load" data={series.gpu} color="var(--chart-gpu)" unit="%" />
        <MetricChart title="VRAM usage" data={series.vram} color="var(--chart-vram)" unit="%" />
      </div>

      {!history.length && (
        <Card>
          <CardContent className="py-10 text-center">
            <div className="text-sm font-medium">Collecting telemetry…</div>
            <div className="text-xs text-muted-foreground mt-1">Charts appear after the first sample (3s). Keep this tab open or switch tabs — history persists.</div>
          </CardContent>
        </Card>
      )}


    </div>
  )
}
