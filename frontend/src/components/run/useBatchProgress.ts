import { useState, useEffect, useMemo } from 'react'
import * as api from '@/lib/api'
import { useAppSelector } from '@/lib/context'

// Per-benchmark row emitted by the server in poll()'s batch_progress.summary.
// Covers every run row in the batch, including not-yet-started ones.
export type BatchSummaryRow = {
  'Run ID': number
  Benchmark: string
  Status: string
  Correct?: number
  Total?: number
  Accuracy?: string
  'Avg TPS'?: number | string
  'Avg TTFT'?: string
  'Total Tokens'?: number
}

// History durations arrive pre-formatted ("3s", "2m 4s", "1h 3m"); anything
// unparseable ("In Progress", "—") yields null instead of a bogus estimate.
function parseDurationToSeconds(s?: string): number | null {
  if (!s) return null
  const m = s.replace(/\s+/g, '').match(/^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$/)
  if (!m) return null
  const [, h, min, sec] = m
  if (h == null && min == null && sec == null) return null
  return (h ? parseInt(h, 10) * 3600 : 0) + (min ? parseInt(min, 10) * 60 : 0) + (sec ? parseInt(sec, 10) : 0)
}

// Compact human label for an ETA like 3720 → "1h 2m", 95 → "1m 35s", 40 → "40s".
function formatDurationHuman(totalSeconds: number): string {
  const s = Math.max(0, Math.round(totalSeconds))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  const remS = s % 60
  if (m < 60) return remS ? `${m}m ${remS}s` : `${m}m`
  const h = Math.floor(m / 60)
  return `${h}h ${m % 60}m`
}

/**
 * Batch progress for the mission-control column: the live batch payload, the
 * per-benchmark summary rows and the clock ETA estimated from run history.
 */
export function useBatchProgress() {
  const activeBatchId = useAppSelector(s => s.activeBatchId)
  const historyRefreshKey = useAppSelector(s => s.historyRefreshKey)
  const batchProgress = useAppSelector(
    s => s.runStatus?.batch_progress,
    (a, b) => JSON.stringify(a) === JSON.stringify(b),
  )
  // Batch history powers the clock ETA below. api.loadHistory() rows are
  // newest-first (Run.id DESC) and carry a pre-formatted Duration for
  // terminal runs; we take the most recent COMPLETED run per benchmark.
  // One fetch per batch change (plus the refresh key, bumped when runs
  // finish) is enough — the old 15s re-fetch only moved a clock whose live
  // ETA already comes from the poll payload's batch_progress.
  const [historyRuns, setHistoryRuns] = useState<api.HistoryEntry[]>([])
  useEffect(() => {
    if (!activeBatchId) return
    let mounted = true
    api.loadHistory(100).then(d => { if (mounted) setHistoryRuns(d.runs || []) }).catch(() => {})
    return () => { mounted = false }
  }, [activeBatchId, historyRefreshKey])

  const activeBatchData = batchProgress?.batch_id ? {
    batch_id: batchProgress.batch_id, completed: batchProgress.completed, total: batchProgress.total, current_benchmark: batchProgress.current_benchmark, eta: batchProgress.eta, progress: batchProgress.progress,
  } : null

  // Per-benchmark rows for the running batch, sorted by Run ID (= creation
  // order = execution order).
  const batchSummary = useMemo<BatchSummaryRow[] | null>(() => {
    const raw = batchProgress?.summary as BatchSummaryRow[] | undefined
    if (!Array.isArray(raw)) return null
    return [...raw].sort((a, b) => (Number(a['Run ID']) || 0) - (Number(b['Run ID']) || 0))
  }, [batchProgress])

  // Clock ETA from history: average the most recent COMPLETED duration of
  // each benchmark still pending/running in this batch, multiply by the
  // number of unfinished rows. Honest-UI rules: shown only when every
  // remaining benchmark has history, or the average covers ≥50% of them
  // (labeled "rough") — otherwise nothing is shown.
  const batchEta = useMemo(() => {
    if (!batchSummary) return null
    const isTerminal = (s: string) => ['COMPLETED', 'FAILED', 'HALTED'].includes(s.toUpperCase())
    const remaining = batchSummary.filter(r => !isTerminal(String(r.Status || '')))
    if (remaining.length === 0) return null
    const latestDur = new Map<string, number>()
    for (const h of historyRuns) {
      if (String(h.Status).toUpperCase() !== 'COMPLETED') continue
      const dur = parseDurationToSeconds(h.Duration)
      if (dur == null) continue
      const key = String(h.Benchmark)
      if (!latestDur.has(key)) latestDur.set(key, dur)
    }
    const present = remaining.map(r => latestDur.get(String(r.Benchmark))).filter((d): d is number => d != null)
    const allCovered = present.length === remaining.length
    if (!allCovered && present.length / remaining.length < 0.5) return null
    if (present.length === 0) return null
    const perBench = present.reduce((a, b) => a + b, 0) / present.length
    const etaSeconds = perBench * remaining.length
    const clock = new Date(Date.now() + etaSeconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    const human = formatDurationHuman(etaSeconds)
    return { text: allCovered ? `≈ ${human} left (ETA ${clock})` : `≈ ${human} left (ETA ${clock}, rough)`, rough: !allCovered }
  }, [batchSummary, historyRuns])

  return { activeBatchData, batchSummary, batchEta }
}

export type BatchProgressController = ReturnType<typeof useBatchProgress>
