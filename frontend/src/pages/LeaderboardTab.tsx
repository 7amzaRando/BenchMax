import { useState, useEffect, useMemo, useRef } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { CopyButton } from '@/components/ui/copy-button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { PendingDeleteBar } from '@/components/history/PendingDeleteBar'
import { LineChart, Line, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, Legend } from 'recharts'
import * as api from '@/lib/api'
import { useAppDispatch, useAppSelector } from '@/lib/context'
import { REDUCED_MOTION } from '@/lib/motion'
import { LoadingState } from '@/components/ui/loading-state'

const DELETE_GRACE_MS = 8000

function Medal({ rank }: { rank: number }) {
  if (rank === 1) return <span className="inline-flex items-center justify-center w-7 h-7 rounded-full bg-amber-400 text-slate-900 text-xs font-bold">1</span>
  if (rank === 2) return <span className="inline-flex items-center justify-center w-7 h-7 rounded-full bg-zinc-400 text-slate-900 text-xs font-bold">2</span>
  if (rank === 3) return <span className="inline-flex items-center justify-center w-7 h-7 rounded-full bg-amber-700 text-white text-xs font-bold">3</span>
  return <span className="inline-flex items-center justify-center w-7 h-7 rounded-full bg-muted text-muted-foreground text-xs font-mono">{rank}</span>
}
const COLS: { key: keyof api.LeaderboardEntry; label: string }[] = [
  { key: 'Run ID', label: 'Run' },
  { key: 'Model', label: 'Model' },
  { key: 'Benchmark', label: 'Benchmark' },
  { key: 'Accuracy', label: 'Accuracy' },
  { key: 'Avg TPS', label: 'TPS' },
  { key: 'Avg TTFT', label: 'TTFT' },
  { key: 'Passed', label: 'Passed' },
  { key: 'Tokens', label: 'Tokens' },
  { key: 'Date', label: 'Date' },
]

/** "926/1000" → 0.926; null when the value is not a pass ratio. */
function passedRatio(v: unknown): number | null {
  const m = String(v ?? '').match(/^\s*(\d+)\s*\/\s*(\d+)/)
  if (!m) return null
  const den = Number(m[2])
  return den > 0 ? Number(m[1]) / den : null
}

/** A value is numeric only when the whole thing is a number (optionally "12%"). */
function numericValue(v: unknown): number | null {
  if (typeof v === 'number') return Number.isFinite(v) ? v : null
  const s = String(v ?? '').trim()
  if (!s) return null
  const n = Number(s.replace(/%$/, ''))
  return Number.isFinite(n) ? n : null
}

/**
 * Compare two leaderboard rows for a column. Text containing digits (model
 * names, "926/1000") must never be coerced to a bogus leading number.
 */
function compareValues(col: keyof api.LeaderboardEntry, a: api.LeaderboardEntry, b: api.LeaderboardEntry): number {
  const va = a[col], vb = b[col]
  let cmp: number
  if (col === 'Date') {
    const da = new Date(String(va)).getTime()
    const db = new Date(String(vb)).getTime()
    cmp = !isNaN(da) && !isNaN(db) ? da - db : String(va).localeCompare(String(vb))
  } else if (col === 'Passed') {
    const pa = passedRatio(va), pb = passedRatio(vb)
    cmp = pa !== null && pb !== null ? pa - pb : String(va).localeCompare(String(vb))
  } else if (col === 'Model' || col === 'Benchmark') {
    cmp = String(va).localeCompare(String(vb))
  } else {
    const na = numericValue(va), nb = numericValue(vb)
    cmp = na !== null && nb !== null ? na - nb : String(va).localeCompare(String(vb))
  }
  // Stable tie-break so equal values don't reshuffle between renders.
  return cmp !== 0 ? cmp : a['Run ID'] - b['Run ID']
}

/** Timestamp for a leaderboard Date ("YYYY-MM-DD HH:MM" or ISO); 0 if invalid. */
export function trendTime(value: unknown): number {
  const t = new Date(String(value).replace(' ', 'T')).getTime()
  return isNaN(t) ? 0 : t
}

export interface ModelTrend {
  benchmarks: string[]
  data: Array<Record<string, number | string | null>>
}

/**
 * Chart data for one model's runs: one series per benchmark on a real time
 * axis. Different benchmarks use different scales (5 samples vs 1000), so
 * they must never be connected as a single line.
 */
export function buildModelTrend(
  entries: api.LeaderboardEntry[],
  model: string,
  benchmark: string,
  hideQuickTests: boolean,
): ModelTrend {
  const filtered = entries
    .filter(e => e.Model === model
      && (!benchmark || e.Benchmark === benchmark)
      && (!hideQuickTests || !e.QuickTest)
      && !!e.Date)
    .sort((a, b) => trendTime(a.Date) - trendTime(b.Date))
  const benchmarks = [...new Set(filtered.map(e => e.Benchmark))]
  const data = filtered.map(e => {
    const acc = parseFloat(String(e.Accuracy).replace(/[^0-9.-]/g, ''))
    return {
      ts: trendTime(e.Date),
      Label: `#${e['Run ID']} · ${e.Date}`,
      [e.Benchmark]: isNaN(acc) ? null : acc,
    }
  })
  return { benchmarks, data }
}

export default function LeaderboardTab({ onDelete }: { onDelete?: () => void }) {
  const dispatch = useAppDispatch()
  const historyRefreshKey = useAppSelector(s => s.historyRefreshKey)
  const benchmarkCount = useAppSelector(s => s.benchmarkCount)
  const [entries, setEntries] = useState<api.LeaderboardEntry[]>([])
  const [sortCol, setSortCol] = useState<keyof api.LeaderboardEntry>('Accuracy')
  const [sortDir, setSortDir] = useState<'asc'|'desc'>('desc')
  const [filter, setFilter] = useState('')
  const [statusMsg, setStatusMsg] = useState('')
  const [exportFormat, setExportFormat] = useState<'CSV'|'JSON'|'XLSX'>('CSV')
  const [showTrend, setShowTrend] = useState(false)
  const [trendModel, setTrendModel] = useState('')
  const [trendBenchmark, setTrendBenchmark] = useState('')
  const [hideQuickTests, setHideQuickTests] = useState(false)
  const [loading, setLoading] = useState(true)
  const [exportBusy, setExportBusy] = useState(false)
  const [deletingId, setDeletingId] = useState<number | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<number | null>(null)
  const [pendingDeleteId, setPendingDeleteId] = useState<number | null>(null)
  const [pendingSeconds, setPendingSeconds] = useState(0)
  const pendingRef = useRef<{ id: number; timer: ReturnType<typeof setTimeout>; expiresAt: number } | null>(null)
  const exportMenuRef = useRef<HTMLDetailsElement>(null)

  useEffect(()=>{ loadLeaderboard()}, [historyRefreshKey])

  const loadSeqRef = useRef(0)
  async function loadLeaderboard(){
    // Sequence guard: effect, refresh button and post-delete reloads can
    // overlap; only the newest response may commit.
    const seq = ++loadSeqRef.current
    setLoading(true); setStatusMsg('')
    try{ const d=await api.loadLeaderboard(); if(seq===loadSeqRef.current) setEntries(d.leaderboard||[])}
    catch{ if(seq===loadSeqRef.current) setStatusMsg('Failed to load leaderboard')}
    finally{ if(seq===loadSeqRef.current) setLoading(false) }
  }

  const filtered = useMemo(()=>{
    let list=entries
    if(hideQuickTests) list=list.filter(e=>!e.QuickTest)
    if(!filter.trim()) return list
    const q=filter.toLowerCase()
    return list.filter(e=> String(e['Run ID']).includes(q) || (e.Model||'').toLowerCase().includes(q) || (e.Benchmark||'').toLowerCase().includes(q))
  },[entries, filter, hideQuickTests])

  const sorted = useMemo(()=>{
    return [...filtered].sort((a,b)=>{
      const cmp = compareValues(sortCol, a, b)
      return sortDir==='asc' ? cmp : -cmp
    })
  },[filtered, sortCol, sortDir])

  // Medals always reflect accuracy rank, even when the table is sorted by
  // another column (the header promises "ranked by accuracy").
  const accuracyRank = useMemo(()=>{
    const ordered=[...entries].sort((a,b)=>
      (numericValue(b.Accuracy) ?? -1) - (numericValue(a.Accuracy) ?? -1) || a['Run ID'] - b['Run ID'])
    const ranks=new Map<number, number>()
    ordered.forEach((e,i)=>ranks.set(e['Run ID'], i+1))
    return ranks
  },[entries])

  function toggleSort(col: keyof api.LeaderboardEntry){ if(sortCol===col) setSortDir(d=>d==='asc'?'desc':'asc'); else { setSortCol(col); setSortDir('desc') } }

  // --- Delete: confirm, then an 8s undo-able grace window (same as History) ---
  async function executeDelete(id: number) {
    setDeletingId(id)
    try{
      const d=await api.deleteLeaderboardEntry(id)
      setEntries(d.leaderboard||[])
      onDelete?.()
    }
    catch{ setStatusMsg('Failed to delete entry') }
    finally{ setDeletingId(null) }
  }

  function stageDelete(id: number) {
    // A second delete flushes the first window so only one grace is open.
    const existing=pendingRef.current
    if(existing){ clearTimeout(existing.timer); pendingRef.current=null; setPendingDeleteId(null); void executeDelete(existing.id) }
    const expiresAt=Date.now()+DELETE_GRACE_MS
    const timer=setTimeout(()=>{
      const current=pendingRef.current
      if(!current) return
      pendingRef.current=null
      setPendingDeleteId(null)
      void executeDelete(current.id)
    }, DELETE_GRACE_MS)
    pendingRef.current={ id, timer, expiresAt }
    setPendingDeleteId(id)
    setPendingSeconds(Math.ceil(DELETE_GRACE_MS/1000))
    setDeleteTarget(null)
  }

  function undoDelete() {
    const p=pendingRef.current
    if(!p) return
    clearTimeout(p.timer)
    pendingRef.current=null
    setPendingDeleteId(null)
  }

  function flushDeleteNow() {
    const p=pendingRef.current
    if(!p) return
    clearTimeout(p.timer)
    pendingRef.current=null
    setPendingDeleteId(null)
    void executeDelete(p.id)
  }

  // Countdown label; the timeout above stays the source of truth for the flush.
  useEffect(()=>{
    if(pendingDeleteId===null) return
    const expiresAt=pendingRef.current?.expiresAt ?? Date.now()
    const iv=setInterval(()=>setPendingSeconds(Math.max(0, Math.ceil((expiresAt-Date.now())/1000))), 1000)
    return ()=>clearInterval(iv)
  },[pendingDeleteId])

  // Switching tabs unmounts this component: flush instead of dropping the delete.
  useEffect(()=>{
    return ()=>{
      const p=pendingRef.current
      if(p){ clearTimeout(p.timer); pendingRef.current=null; void executeDelete(p.id) }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[])

  function handleViewInHistory(runId:number){
    // History is paginated and lazily loaded: hand it the run id and let it
    // page/scroll to the row instead of racing a fixed timeout.
    dispatch({ type:'SET_HISTORY_FOCUS_RUN', payload:runId })
    dispatch({ type:'SET_ACTIVE_TAB', payload:'history' })
  }

  function closeExportMenu(){ exportMenuRef.current?.removeAttribute('open') }

  function handleExportLB(){
    // Browser-side for CSV (properly escaped) and JSON; Excel goes through
    // the server export (a real .xlsx writer is not bundled client-side).
    closeExportMenu()
    if (exportFormat === 'XLSX') {
      setExportBusy(true)
      api.downloadAuthorized('/export/leaderboard?format=XLSX', 'leaderboard.xlsx')
        .catch(err => setStatusMsg(`Server export failed: ${String(err?.message || err)}`))
        .finally(() => setExportBusy(false))
      return
    }
    const csvCell = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`
    const data = exportFormat==='CSV'
      ? 'Run ID,Model,Benchmark,Accuracy,Needles,Context K,Avg TPS,Avg TTFT,Avg Prompt TPS,Passed,Tokens,Date\n' + sorted.map(e=>[e['Run ID'],e.Model,e.Benchmark,e.Accuracy,e.Needles,e['Context K'],e['Avg TPS'],e['Avg TTFT'],e['Avg Prompt TPS'],e.Passed,e.Tokens,e.Date].map(csvCell).join(',')).join('\n')
      : JSON.stringify(sorted, null, 2)
    const blob=new Blob([data],{ type: exportFormat==='CSV'?'text/csv':'application/json' }); const url=URL.createObjectURL(blob); const a=document.createElement('a'); a.href=url; a.download=`leaderboard.${exportFormat.toLowerCase()}`; document.body.appendChild(a); a.click(); a.remove(); setTimeout(()=>URL.revokeObjectURL(url), 0)
  }

  return (
    <div className="space-y-5 max-w-[1680px] w-full">
      {/* header */}
      <div className="rounded-xl border bg-gradient-to-br from-amber-500/10 via-orange-500/5 to-transparent dark:from-amber-500/15 dark:via-orange-500/10 p-4 flex flex-wrap items-center gap-3">
        <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-amber-400 to-orange-500 flex items-center justify-center text-white shadow-sm">🏆</div>
        <div>
          <h2 className="text-sm font-bold tracking-tight font-display">Leaderboard</h2>
          <p className="text-xs text-muted-foreground">Completed runs ranked by accuracy. Compare models and track trends.</p>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <Badge variant="soft">{entries.length} entries</Badge>
          <Badge variant="outline" className="hidden sm:inline-flex font-mono">{benchmarkCount ?? '…'} benchmarks</Badge>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Input placeholder="Filter by model, benchmark or ID…" value={filter} onChange={e=>setFilter(e.target.value)} className="h-8 text-xs max-w-[260px]" />
        <label className="flex items-center gap-1.5 text-xs cursor-pointer"><input type="checkbox" checked={hideQuickTests} onChange={e=>setHideQuickTests(e.target.checked)} className="rounded" /> Hide quick tests</label>
        <div className="ml-auto flex gap-2 items-center">
          <div className="flex items-stretch rounded-lg border border-border bg-card overflow-hidden">
            <select aria-label="Export format" className="h-8 text-xs border-0 bg-transparent px-2 focus:outline-none" value={exportFormat} onChange={e=>setExportFormat(e.target.value as 'CSV'|'JSON'|'XLSX')}><option value="CSV">CSV</option><option value="JSON">JSON</option><option value="XLSX">Excel</option></select>
            <div className="w-px bg-border" />
            <details ref={exportMenuRef} className="relative group">
              <summary className="h-8 flex items-center gap-1.5 px-3 text-xs font-medium cursor-pointer select-none hover:bg-muted list-none [&::-webkit-details-marker]:hidden">
                Export <span className="text-[9px] text-muted-foreground group-open:rotate-180 transition-transform">▾</span>
              </summary>
              <div className="absolute right-0 mt-1 z-20 w-56 rounded-lg border border-border bg-card shadow-lg p-1.5">
                <button onClick={handleExportLB} className="w-full text-left px-2.5 py-2 rounded-md text-xs hover:bg-muted">{exportFormat === 'XLSX' ? 'Download (server, Excel)' : 'Download (browser-side)'}</button>
                <button disabled={exportBusy} onClick={() => {
                  closeExportMenu()
                  setExportBusy(true)
                  api.downloadAuthorized(`/export/leaderboard?format=${exportFormat}`, `leaderboard.${exportFormat === 'XLSX' ? 'xlsx' : exportFormat.toLowerCase()}`)
                    .catch(err => setStatusMsg(`Server export failed: ${String(err?.message || err)}`))
                    .finally(() => setExportBusy(false))
                }} className="w-full text-left px-2.5 py-2 rounded-md text-xs hover:bg-muted disabled:opacity-60">{exportBusy ? 'Exporting…' : 'Server export'}</button>
              </div>
            </details>
          </div>
          <Button variant="outline" size="sm" onClick={loadLeaderboard} loading={loading} title="Refresh leaderboard" aria-label="Refresh leaderboard">↻</Button>
          <Button variant={showTrend?'default':'outline'} size="sm" onClick={()=>setShowTrend(!showTrend)}>{showTrend?'Hide trend':'Trend'}</Button>
        </div>
        <span className="text-xs text-muted-foreground font-mono w-full sm:w-auto">{sorted.length} / {entries.length}</span>
        {statusMsg && <span className="text-xs text-muted-foreground w-full">{statusMsg}</span>}
      </div>

      {showTrend && (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm flex flex-wrap items-center gap-2">
              Performance trend
              <select className="h-7 text-xs rounded-lg border bg-card px-2" value={trendModel} onChange={e=>setTrendModel(e.target.value)}><option value="">Select model…</option>{[...new Set(entries.map(e=>e.Model))].map(m=><option key={m} value={m}>{m}</option>)}</select>
              <select className="h-7 text-xs rounded-lg border bg-card px-2" value={trendBenchmark} onChange={e=>setTrendBenchmark(e.target.value)}><option value="">All benchmarks</option>{[...new Set(entries.map(e=>e.Benchmark))].map(b=><option key={b} value={b}>{b}</option>)}</select>
            </CardTitle>
            <CardDescription>Accuracy over time for a model and benchmark, the latest accuracy per benchmark for a model, or average accuracy per model for a benchmark.</CardDescription>
          </CardHeader>
          <CardContent className={trendBenchmark && !trendModel ? 'h-52' : 'h-64'} role="img" aria-label={trendModel ? (trendBenchmark ? `Accuracy over time for ${trendBenchmark}` : 'Latest accuracy per benchmark for the selected model') : trendBenchmark ? `Average accuracy per model for ${trendBenchmark}` : 'Performance trend chart'}>
            {trendModel ? (()=>{
              const { benchmarks, data } = buildModelTrend(entries, trendModel, trendBenchmark, hideQuickTests)
              if (trendBenchmark) {
                const points = data.filter(d => d[trendBenchmark] != null)
                if (points.length < 2) return <div className="text-sm text-muted-foreground text-center pt-10">Need at least 2 runs of {trendBenchmark} for a trend.</div>
                return <ResponsiveContainer width="100%" height="100%"><LineChart data={points}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="ts" type="number" domain={['dataMin','dataMax']} tickFormatter={(t)=>new Date(Number(t)).toLocaleDateString()} stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} domain={[0,100]} /><Tooltip labelFormatter={(t)=>new Date(Number(t)).toLocaleString()} formatter={(v)=>[`${v}%`, trendBenchmark]} /><Line isAnimationActive={!REDUCED_MOTION} type="monotone" dataKey={trendBenchmark} name={trendBenchmark} stroke="var(--chart-accuracy)" strokeWidth={2} dot={{ r:3 }} /></LineChart></ResponsiveContainer>
              }
              // No benchmark chosen: a line across different benchmarks is
              // meaningless (different scales), so show a profile instead.
              const latest = benchmarks.flatMap(b => {
                const rows = data.filter(d => d[b] != null)
                const last = rows[rows.length - 1]
                return last ? [{ Benchmark: b, AccuracyNum: Number(last[b]) }] : []
              }).sort((a,b)=>b.AccuracyNum-a.AccuracyNum)
              if (!latest.length) return <div className="text-sm text-muted-foreground text-center pt-10">No accuracy data for this model.</div>
              return <ResponsiveContainer width="100%" height="100%"><BarChart data={latest} layout="vertical" margin={{ left: 8, right: 16 }}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" horizontal={false} /><XAxis type="number" domain={[0,100]} stroke="var(--chart-axis)" fontSize={11} /><YAxis type="category" dataKey="Benchmark" width={150} tickFormatter={(b)=>String(b).length>22?String(b).slice(0,22)+'…':String(b)} stroke="var(--chart-axis)" fontSize={11} /><Tooltip formatter={(v)=>[`${v}%`, 'Accuracy']} /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="AccuracyNum" name="Accuracy %" fill="var(--chart-category)" radius={[0,4,4,0]} /></BarChart></ResponsiveContainer>
            })() : trendBenchmark ? (()=>{
              const models=[...new Set(entries.filter(e=> e.Benchmark===trendBenchmark && e.Date && (!hideQuickTests || !e.QuickTest)).map(e=>e.Model))]
              if(!models.length) return <div className="text-sm text-muted-foreground text-center pt-10">No data for this benchmark.</div>
              const grouped:Record<string,number[]>={}; entries.filter(e=> e.Benchmark===trendBenchmark && e.Date && (!hideQuickTests || !e.QuickTest)).forEach(e=>{ const acc=parseFloat(String(e.Accuracy).replace(/[^0-9.-]/g,'')); if(!isNaN(acc)){ if(!grouped[e.Model]) grouped[e.Model]=[]; grouped[e.Model].push(acc)}})
              const barData=Object.entries(grouped).map(([model,vals])=>({ Model: model.length>18? model.slice(0,18)+'…': model, AccuracyNum: Math.round((vals.reduce((a,b)=>a+b,0)/vals.length)*100)/100}))
              return <ResponsiveContainer width="100%" height="100%"><BarChart data={barData}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Model" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} domain={[0,100]} /><Tooltip /><Legend /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="AccuracyNum" name="Accuracy %" fill="var(--chart-category)" /></BarChart></ResponsiveContainer>
            })() : <div className="text-sm text-muted-foreground text-center pt-10">Select a model to see accuracy over time, or a benchmark to compare models.</div>}
          </CardContent>
        </Card>
      )}

      <Card>
        <CardContent className="p-0 overflow-auto max-h-[560px]">
          <table className="w-full text-sm">
            <thead className="bg-muted/70 sticky top-0 backdrop-blur text-[11px] tracking-widest uppercase">
              <tr>
                <th className="p-2.5 text-left w-14">Rank</th>
                {COLS.map(c=>(
                  <th key={String(c.key)} aria-sort={sortCol===c.key ? (sortDir==='asc'?'ascending':'descending') : 'none'} className="p-2.5 text-left font-semibold text-muted-foreground whitespace-nowrap">
                    <button type="button" onClick={()=>toggleSort(c.key)} className="inline-flex items-center gap-1 uppercase tracking-widest hover:text-foreground">
                      {c.label}{sortCol===c.key && <span className="text-primary">{sortDir==='asc'?'▲':'▼'}</span>}
                    </button>
                  </th>
                ))}
                <th className="p-2.5 text-left">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {sorted.map((e,i)=>(
                <tr key={e['Run ID']} className={`hover:bg-muted/40 ${i===0?'bg-amber-50/60 dark:bg-amber-950/15': i===1?'bg-zinc-50 dark:bg-zinc-900/30': i===2?'bg-orange-50/50 dark:bg-orange-950/10':''}`}>
                  <td className="p-2"><Medal rank={accuracyRank.get(e['Run ID']) ?? i+1} /></td>
                  <td className="p-2 font-mono text-xs">{e['Run ID']}</td>
                  <td className="p-2"><span className="inline-flex items-center gap-1.5 text-xs font-medium truncate max-w-[160px]">{e.Model}<CopyButton value={e.Model} /></span></td>
                  <td className="p-2 text-xs"><span className="inline-flex items-center gap-1.5">{e.Benchmark}{e.Benchmark==='NIAHS' && e['Context K'] && e['Context K']!=='—' && <Badge variant="outline" className="text-[10px] px-1 py-0 font-mono" title="NIAHS context length">{e['Context K']}</Badge>}</span></td>
                  <td className="p-2"><Badge variant={parseFloat(e.Accuracy)>=80 ? 'success' : parseFloat(e.Accuracy)>=50 ? 'soft' : 'danger'} className="text-[11px]">{e.Accuracy}</Badge></td>
                  <td className="p-2 font-mono text-xs">{e['Avg TPS']}</td>
                  <td className="p-2 font-mono text-xs">{e['Avg TTFT']}</td>
                  <td className="p-2 text-xs">{e.Passed}</td>
                  <td className="p-2 font-mono text-xs">{e.Tokens}</td>
                  <td className="p-2 text-xs whitespace-nowrap">{e.Date}</td>
                  <td className="p-2"><div className="flex gap-1"><Button variant="outline" size="xs" onClick={()=>handleViewInHistory(e['Run ID'])}>View</Button><Button variant="ghost" size="xs" className="text-muted-foreground hover:text-red-600" disabled={deletingId !== null || pendingDeleteId !== null} loading={deletingId === e['Run ID']} loadingText="" onClick={()=>setDeleteTarget(e['Run ID'])}>Delete</Button></div></td>
                </tr>
              ))}
              {!sorted.length && (
                <tr><td colSpan={11} className="p-8 text-center text-sm text-muted-foreground">
                  {loading
                    ? <LoadingState label="Loading leaderboard…" className="justify-center text-sm" />
                    : filter ? 'No entries match filter.' : 'No completed runs yet. Complete a benchmark to appear here.'}
                </td></tr>
              )}
            </tbody>
          </table>
        </CardContent>
      </Card>

      <ConfirmDialog
        open={deleteTarget !== null}
        onOpenChange={o => { if (!o) setDeleteTarget(null) }}
        onConfirm={() => { if (deleteTarget !== null) stageDelete(deleteTarget) }}
        title="Delete run"
        description={`Delete run #${deleteTarget}? It will be removed after an 8-second grace period — you can undo from the banner.`}
        confirmText="Delete"
      />
      {pendingDeleteId !== null && (
        <PendingDeleteBar kind="single" count={1} seconds={pendingSeconds} onUndo={undoDelete} onDeleteNow={flushDeleteNow} />
      )}
    </div>
  )
}
