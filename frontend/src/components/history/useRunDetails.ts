import { useState, useEffect, useMemo, useRef } from 'react'
import * as api from '@/lib/api'
import type { TurnMessage } from '@/lib/api'
import { useAppDispatch, useAppSelector } from '@/lib/context'
import { useToast } from '@/components/ui/toast-provider'
import type { ExportFormatValue } from '@/components/ui/export-format-select'
import { errMsg, parseSummary, sampleTokens } from './format'
import type { SampleSort } from './QuestionsTable'

type SetLoadError = (message: string | null) => void

/**
 * State and actions behind the run-analysis pane: the details fetch, sample
 * grouping/sorting/column flags, diff generation, the sample inspector,
 * rescore, retry-failed and run export.
 */
export function useRunDetails(setLoadError: SetLoadError) {
  const dispatch = useAppDispatch()
  const activeTab = useAppSelector(s => s.activeTab)
  const { toast } = useToast()
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null)
  const [runDetails, setRunDetails] = useState<api.RunDetails | null>(null)
  const [detailsLoading, setDetailsLoading] = useState(false)
  const [selectedTask, setSelectedTask] = useState('')
  const [diffHtml, setDiffHtml] = useState('')
  const [diffAttempted, setDiffAttempted] = useState(false)
  const [diffBusy, setDiffBusy] = useState(false)
  // Sample inspector drawer (opened from a Task cell). Meta is fetched on
  // click — never at mount, so partial API mocks don't start unexpected I/O.
  const [inspected, setInspected] = useState<{ sample: api.RunSample; meta: api.SampleMetaResponse | null } | null>(null)
  const [inspectLoading, setInspectLoading] = useState(false)
  const [inspectError, setInspectError] = useState('')
  const inspectSeqRef = useRef(0)
  // Rescore-failed control: preview on click, confirm with an explicit dry-run
  // choice, then reload the run + bump history like a retry does.
  const [rescoreOpen, setRescoreOpen] = useState(false)
  const [rescoreBusy, setRescoreBusy] = useState(false)
  const [rescorePreview, setRescorePreview] = useState<api.RescorePreview | null>(null)
  const [rescoreDryRun, setRescoreDryRun] = useState(false)
  const [exportBusy, setExportBusy] = useState(false)
  const [depthResults, setDepthResults] = useState<api.DepthResult[]>([])
  const [showConversation, setShowConversation] = useState(false)
  const [sampleCategoryFilter, setSampleCategoryFilter] = useState('__all')
  // null = dataset order; clicking a Questions header sorts within each category.
  const [sampleSort, setSampleSort] = useState<SampleSort | null>(null)
  // Retry-failed action state for the details header.
  const [retryMenuOpen, setRetryMenuOpen] = useState(false)
  const [retryMaxTokens, setRetryMaxTokens] = useState('')
  const [retryBusy, setRetryBusy] = useState(false)
  // Benchmark meta (runtime_generated flag) for the retry button's disabled state.
  const [benchMetaMap, setBenchMetaMap] = useState<Record<string, { runtime_generated?: boolean }>>({})

  const mountedRef = useRef(true)
  useEffect(() => {
    // StrictMode runs setup→cleanup→setup: without re-setting true on the
    // second setup every guarded async result is dropped in dev.
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])
  const loadDetailsRunIdRef = useRef<number | null>(null)

  useEffect(() => {
    if (activeTab !== 'history') return
    api.getBenchmarks().then(d => {
      const m: Record<string, { runtime_generated?: boolean }> = {}
      ;(d.benchmarks || []).forEach(b => { m[b.name] = { runtime_generated: b.runtime_generated } })
      setBenchMetaMap(m)
    }).catch(() => { /* non-fatal — retry button just stays enabled-looking */ })
  }, [activeTab])

  async function loadDetails(runId: number, loadAll = false) {
    loadDetailsRunIdRef.current = runId
    setRetryMenuOpen(false)
    // Reset the selected task too: keeping it across a run switch let "Generate
    // diff" target a task the new run does not have.
    setSelectedTask('')
    setSelectedRunId(runId); setDiffHtml(''); setDiffAttempted(false); setRunDetails(null); setLoadError(null); setDepthResults([]); setSampleCategoryFilter('__all'); setSampleSort(null)
    setDetailsLoading(true)
    try {
      const data = await api.loadRunDetails(runId, loadAll ? undefined : 200)
      if (!mountedRef.current || loadDetailsRunIdRef.current !== runId) return
      setRunDetails(data)
      // A malformed sample can carry no task id — never select the empty value.
      if (data.samples?.length) setSelectedTask(data.samples.map(api.sampleTask).find(Boolean) ?? '')
      const isNIAHS = data.benchmark_name === 'NIAHS' || data.summary?.includes('NIAHS')
      if (isNIAHS) {
        try {
          const d = await api.loadDepthResults(runId)
          if (mountedRef.current && loadDetailsRunIdRef.current === runId) setDepthResults(d.results || [])
        } catch {
          // Never show an empty depth chart as if it were valid data.
          setLoadError('Failed to load depth results for this run')
        }
      }
    } catch {
      if (mountedRef.current && loadDetailsRunIdRef.current === runId) {
        setLoadError('Failed to load run details')
      }
    } finally {
      if (mountedRef.current && loadDetailsRunIdRef.current === runId) setDetailsLoading(false)
    }
  }

  /** Drop the selected run without touching batch/comparison panels. */
  function detach() {
    setSelectedRunId(null); setRunDetails(null); setDetailsLoading(false)
  }

  function clearDiff() {
    setDiffHtml(''); setDiffAttempted(false)
  }

  async function handleDiff() {
    if (!selectedRunId || !selectedTask || diffBusy) return
    const runId = selectedRunId
    setLoadError(null); setDiffAttempted(true); setDiffBusy(true)
    try {
      const data = await api.getDiff(runId, selectedTask)
      // The user may have switched runs while the diff was in flight: never
      // render one run's diff under another.
      if (mountedRef.current && loadDetailsRunIdRef.current === runId) {
        setDiffHtml(data.html || '')
      }
    } catch {
      if (mountedRef.current && loadDetailsRunIdRef.current === runId) {
        setLoadError('Failed to generate diff')
      }
    } finally { setDiffBusy(false) }
  }

  // Open the inspector for one row and fetch its sample_meta. The request is
  // keyed by a sequence number so a slow earlier response can't overwrite a
  // newer click; the fetch is strictly click-driven (never mount-time).
  async function handleInspect(s: api.RunSample) {
    const seq = ++inspectSeqRef.current
    setInspected({ sample: s, meta: null })
    setInspectError('')
    setInspectLoading(true)
    const rawId = s.ID ?? (s as Record<string, unknown>).id
    const sampleId = typeof rawId === 'number' ? rawId : Number(rawId)
    if (selectedRunId === null || !Number.isFinite(sampleId)) {
      if (seq === inspectSeqRef.current) {
        setInspectError('Cannot inspect this sample — no run or numeric sample ID is available.')
        setInspectLoading(false)
      }
      return
    }
    try {
      const meta = await api.getRunSampleMeta(selectedRunId, sampleId)
      if (seq === inspectSeqRef.current && mountedRef.current) setInspected({ sample: s, meta })
    } catch (e: unknown) {
      if (seq === inspectSeqRef.current && mountedRef.current) {
        setInspectError(`Failed to load sample metadata: ${errMsg(e)}`)
      }
    } finally {
      if (seq === inspectSeqRef.current && mountedRef.current) setInspectLoading(false)
    }
  }

  function closeInspector() {
    inspectSeqRef.current++
    setInspected(null)
    setInspectError('')
    setInspectLoading(false)
  }

  // Run id the open preview belongs to: confirm must never target another.
  const rescoreRunIdRef = useRef<number | null>(null)

  async function handleRescoreClick() {
    if (selectedRunId === null || rescoreBusy) return
    const runId = selectedRunId
    setRescoreBusy(true)
    setRescorePreview(null)
    try {
      const preview = await api.getRescorePreview(runId)
      if (!mountedRef.current || loadDetailsRunIdRef.current !== runId) return
      rescoreRunIdRef.current = runId
      if (!preview.eligible) {
        toast({ title: 'Rescore unavailable', description: preview.reason || 'This run cannot be re-scored.', variant: 'warning' })
        setRescoreOpen(false)
        return
      }
      setRescorePreview(preview)
      setRescoreOpen(true)
    } catch (e: unknown) {
      toast({ title: 'Rescore preview failed', description: errMsg(e), variant: 'error' })
    } finally {
      if (mountedRef.current) setRescoreBusy(false)
    }
  }

  async function confirmRescore() {
    if (selectedRunId === null) return
    if (rescoreRunIdRef.current !== selectedRunId) {
      // Preview was for another run: close and refetch rather than rescoring
      // the wrong one with A's preview on screen.
      setRescoreOpen(false)
      setRescorePreview(null)
      return
    }
    const runId = selectedRunId
    setRescoreBusy(true)
    setRescoreOpen(false)
    try {
      const res = await api.rescoreRun(runId, { dry_run: rescoreDryRun })
      toast({
        title: rescoreDryRun ? 'Rescore dry run complete' : 'Rescore complete',
        description: `${res.changed} changed / ${res.scored} scored${res.dry_run ? ' (dry run — nothing saved)' : ''}.`,
        variant: 'success',
      })
      // Only refresh if the user is still looking at the rescored run.
      if (loadDetailsRunIdRef.current === runId) await loadDetails(runId)
      dispatch({ type: 'INCREMENT_HISTORY_REFRESH' })
    } catch (e: unknown) {
      toast({ title: 'Rescore failed', description: errMsg(e), variant: 'error' })
    } finally {
      setRescoreBusy(false)
    }
  }

  useEffect(() => { setShowConversation(false) }, [selectedTask])

  async function handleRetryFailed(runId: number, failedCount: number, failureType?: api.FailureType, onRunsChanged?: () => void) {
    setRetryMenuOpen(false)
    if (retryBusy) return
    setRetryBusy(true)
    try {
      const opts: api.RetryFailedOptions = {}
      if (failureType) opts.failure_types = [failureType]
      const budget = Number(retryMaxTokens)
      if (Number.isFinite(budget) && budget > 0) opts.max_completion_tokens = Math.floor(budget)
      const res = await api.retryFailedSamples(runId, opts)
      const count = res.retried ?? failedCount
      toast({
        title: `Retrying ${count}${failureType ? ` ${failureType}` : ''} samples in run #${res.run_id}`,
        description: res.message, variant: 'success',
      })
      onRunsChanged?.()
      dispatch({ type: 'INCREMENT_HISTORY_REFRESH' })
    } catch (e: unknown) {
      toast({ title: 'Retry failed', description: errMsg(e), variant: 'error' })
    } finally {
      setRetryBusy(false)
    }
  }

  function handleExportRun(format: ExportFormatValue) {
    if (selectedRunId === null) return
    setExportBusy(true)
    api.downloadAuthorized(
      format === 'MD' ? `/export/runs/${selectedRunId}/markdown` : `/export/runs/${selectedRunId}?format=${format}`,
      format === 'MD' ? `run_${selectedRunId}.md` : `run_${selectedRunId}.${format === 'XLSX' ? 'xlsx' : format.toLowerCase()}`,
    ).catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
      .finally(() => setExportBusy(false))
  }

  // Group run-detail samples by per-question category (from scoring_details;
  // falls back to task-id prefix, then benchmark name, so single-category
  // benchmarks still show one group). Powers the category filter + headers.
  const sampleGroups = useMemo(() => {
    const samples = runDetails?.samples || []
    const benchName = runDetails?.benchmark_name || ''
    const catOf = (s: api.RunSample): string => {
      const raw = api.sampleCategory(s)
      if (raw && raw !== 'unknown') return raw
      const task = api.sampleTask(s)
      if (task.includes('/')) return task.split('/')[0]
      return benchName || 'Uncategorized'
    }
    const map = new Map<string, api.RunSample[]>()
    for (const s of samples) {
      const c = catOf(s)
      if (!map.has(c)) map.set(c, [])
      map.get(c)!.push(s)
    }
    const groups = [...map.entries()].map(([name, rows]) => {
      const correct = rows.filter(s => s.Correct === '✅').length
      return { name, rows, correct, total: rows.length, pct: rows.length ? Number((correct / rows.length * 100).toFixed(2)) : 0 }
    })
    groups.sort((a, b) => a.name.localeCompare(b.name))
    return groups
  }, [runDetails])

  const visibleSampleGroups = useMemo(() => {
    const groups = sampleCategoryFilter === '__all' ? sampleGroups : sampleGroups.filter(g => g.name === sampleCategoryFilter)
    if (!sampleSort) return groups
    const { col, dir } = sampleSort
    const sortValue = (s: api.RunSample): string | number => {
      switch (col) {
        case 'task': return api.sampleTask(s)
        case 'result': return s.Correct === '✅' ? 1 : 0
        case 'ttft': return api.sampleTtft(s)
        case 'tps': return api.sampleTps(s)
        case 'tokens': return sampleTokens(s)
        case 'elapsed': return api.sampleElapsed(s)
      }
    }
    const sign = dir === 'asc' ? 1 : -1
    return groups.map(g => {
      const rows = [...g.rows].sort((a, b) => {
        const va = sortValue(a), vb = sortValue(b)
        if (col === 'task') return String(va).localeCompare(String(vb)) * sign
        const na = parseFloat(String(va).replace(/[^0-9.-]/g, ''))
        const nb = parseFloat(String(vb).replace(/[^0-9.-]/g, ''))
        const ma = Number.isNaN(na), mb = Number.isNaN(nb)
        // Missing values sink to the bottom in both directions.
        if (ma || mb) return ma && mb ? 0 : ma ? 1 : -1
        return (na - nb) * sign
      })
      return { ...g, rows }
    })
  }, [sampleGroups, sampleCategoryFilter, sampleSort])

  function handleSampleSort(col: NonNullable<SampleSort>['col']) {
    setSampleSort(s => s && s.col === col ? { col, dir: s.dir === 'asc' ? 'desc' : 'asc' } : { col, dir: col === 'task' ? 'asc' : 'desc' })
  }

  // Hide columns that carry no data for this run (Elapsed/Error are usually
  // empty dashes on normal runs) instead of showing dead columns.
  const sampleColumnFlags = useMemo(() => {
    const rows = visibleSampleGroups.flatMap(g => g.rows)
    return {
      elapsed: rows.some(s => String(api.sampleElapsed(s)) !== '—'),
      error: rows.some(s => api.sampleError(s)),
    }
  }, [visibleSampleGroups])
  const sampleColumnCount = 5 + (sampleColumnFlags.elapsed ? 1 : 0) + (sampleColumnFlags.error ? 1 : 0)

  // Analysis-pane derivations (formerly inline JSX IIFEs). Keeping them in
  // useMemo means no recompute on unrelated selection/hover state changes.
  const conversation = useMemo(() => {
    const sel = runDetails?.samples.find(s => api.sampleTask(s) === selectedTask)
    if (!sel) return null
    const { turns, parseError } = api.sampleTurns(sel)
    const assistantTurns = turns.filter(t => t.role === 'assistant' && (t.turn ?? -1) >= 0)
    return { turns: turns as TurnMessage[], assistantTurns, parseError }
  }, [runDetails, selectedTask])

  const summaryPairs = useMemo(() => parseSummary(runDetails?.summary || ''), [runDetails])

  const tokenStats = useMemo(() => {
    const samples = runDetails?.samples || []
    const n = samples.length || 1
    const totalTokens = samples.reduce((sum, x) => sum + (x.Tokens ?? ((x.Thinking || 0) + (x.Response || 0))), 0)
    return {
      avgTotal: totalTokens / n,
      avgThink: samples.reduce((sum, x) => sum + (x.Thinking || 0), 0) / n,
      avgResp: samples.reduce((sum, x) => sum + (x.Response || 0), 0) / n,
    }
  }, [runDetails])

  const positiveValues = (pick: (s: api.RunSample) => string | number) =>
    (runDetails?.samples || []).map(s => parseFloat(String(pick(s)))).filter(v => v > 0)
  const mean = (vals: number[]) => vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : 0
  const ttftAvg = useMemo(() => mean(positiveValues(api.sampleTtft)), [runDetails])
  const tpsAvg = useMemo(() => mean(positiveValues(api.sampleTps)), [runDetails])

  const depthData = useMemo(() => {
    const buckets = [10, 25, 50, 75, 90]
    return buckets.map(d => {
      const samples = depthResults.filter(r => Math.round(r.depth * 100) === d)
      const correct = samples.filter(r => r.correct).length
      return { Depth: `${d}%`, Accuracy: samples.length ? Number((correct / samples.length * 100).toFixed(2)) : 0, Total: samples.length }
    }).filter(d => d.Total > 0)
  }, [depthResults])

  const failedCount = runDetails?.failed_tasks?.length ?? 0
  const failureBreakdown = runDetails?.failure_breakdown
  const failureTotal = runDetails?.failure_total ?? failedCount
  const isRuntimeGenerated = (benchName: string) => !!benchName && !!benchMetaMap[benchName]?.runtime_generated

  return {
    selectedRunId, runDetails, detailsLoading, selectedTask, setSelectedTask,
    loadDetails, detach, clearDiff,
    diffHtml, diffAttempted, diffBusy, handleDiff,
    inspected, inspectLoading, inspectError, handleInspect, closeInspector,
    rescoreOpen, setRescoreOpen, rescoreBusy, rescorePreview, rescoreDryRun, setRescoreDryRun,
    handleRescoreClick, confirmRescore,
    exportBusy, handleExportRun,
    showConversation, setShowConversation,
    sampleCategoryFilter, setSampleCategoryFilter,
    sampleSort, handleSampleSort,
    sampleGroups, visibleSampleGroups, sampleColumnFlags, sampleColumnCount,
    conversation, summaryPairs, tokenStats, ttftAvg, tpsAvg, depthData,
    retryMenuOpen, setRetryMenuOpen, retryMaxTokens, setRetryMaxTokens, retryBusy,
    handleRetryFailed, isRuntimeGenerated,
    failedCount, failureBreakdown, failureTotal,
  }
}

export type RunDetailsController = ReturnType<typeof useRunDetails>
