import { useState, useEffect, useMemo, useRef, useCallback } from 'react'
import { useToast } from '@/components/ui/toast-provider'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Hint } from '@/components/ui/hint'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { SampleInspectorDrawer } from '@/components/SampleInspectorDrawer'
import { SkeletonCard } from '@/components/Skeleton'
import { RunTelemetryCharts } from '@/components/RunTelemetryCharts'
import * as api from '@/lib/api'
import { useAppDispatch, useAppSelector } from '@/lib/context'
import ExportFormatSelect from '@/components/ui/export-format-select'
import ChartEmpty from '@/components/ui/chart-empty'
import type { TurnMessage } from '@/lib/api'
import { parseSummary, errMsg, sampleTokens } from '@/components/history/format'
import { HistoryStatsStrip } from '@/components/history/HistoryStatsStrip'
import { ResumeQueueBanner } from '@/components/history/ResumeQueueBanner'
import { PAGE_SIZE, RunsList } from '@/components/history/RunsList'
import { RunDetailsHeader } from '@/components/history/RunDetailsHeader'
import { RunSummaryCard } from '@/components/history/RunSummaryCard'
import { QuestionsTable } from '@/components/history/QuestionsTable'
import { DiffPanel } from '@/components/history/DiffPanel'
import { ConversationPanel } from '@/components/history/ConversationPanel'
import { RunChartsGrid } from '@/components/history/RunChartsGrid'
import { BatchSummaryPanel } from '@/components/history/BatchSummaryPanel'
import { ComparisonPanel } from '@/components/history/ComparisonPanel'
import { DangerZone } from '@/components/history/DangerZone'
import { PendingDeleteBar } from '@/components/history/PendingDeleteBar'
import { RescoreDialog } from '@/components/history/RescoreDialog'

const DELETE_GRACE_MS = 8000

interface PendingDelete {
  runs: api.HistoryEntry[] | null
  kind: 'single' | 'bulk' | 'clear'
  ids: number[]
  timer: ReturnType<typeof setTimeout>
  expiresAt: number
}

export default function HistoryResultsTab({ onRerun }: { onRerun?: (model: string, benchmark: string, params: Record<string, unknown>) => void }) {
  const dispatch = useAppDispatch()
  const activeTab = useAppSelector(s => s.activeTab)
  const historyRefreshKey = useAppSelector(s => s.historyRefreshKey)
  const [runs, setRuns] = useState<api.HistoryEntry[]>([])
  // Bounded first load (500); total lets the header offer "Load all" instead
  // of always aggregating every run on the server.
  const [historyTotal, setHistoryTotal] = useState(0)
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null)
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set())
  const anchorRef = useRef<number | null>(null)
  const [runDetails, setRunDetails] = useState<api.RunDetails | null>(null)
  const [detailsLoading, setDetailsLoading] = useState(false)
  const [batchId, setBatchId] = useState('')
  const [batchSummary, setBatchSummary] = useState<api.BatchSummary | null>(null)
  const [compareIds, setCompareIds] = useState('')
  const [comparison, setComparison] = useState<api.ComparisonResult | null>(null)
  const [clearConfirm, setClearConfirm] = useState('')
  const [diffHtml, setDiffHtml] = useState('')
  const [diffAttempted, setDiffAttempted] = useState(false)
  const [selectedTask, setSelectedTask] = useState('')
  // Sample inspector drawer (opened from a Task cell). Meta is fetched on
  // click — never at mount, so partial API mocks don't start unexpected I/O.
  const [inspected, setInspected] = useState<{ sample: api.RunSample; meta: api.SampleMetaResponse | null } | null>(null)
  const [inspectLoading, setInspectLoading] = useState(false)
  const [inspectError, setInspectError] = useState('')
  const inspectSeqRef = useRef(0)
  // Rescore-failed control: preview on click, confirm with an explicit dry-run
  // choice, then reload the run + bump history like handleRetryFailed does.
  const [rescoreOpen, setRescoreOpen] = useState(false)
  const [rescoreBusy, setRescoreBusy] = useState(false)
  const [diffBusy, setDiffBusy] = useState(false)
  const [retryBusy, setRetryBusy] = useState(false)
  const [notesSaving, setNotesSaving] = useState(false)
  const [exportBusy, setExportBusy] = useState(false)
  const [rescorePreview, setRescorePreview] = useState<api.RescorePreview | null>(null)
  const [rescoreDryRun, setRescoreDryRun] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [sortColumn, setSortColumn] = useState<string>('Run ID')
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc')
  const [historyFilter, setHistoryFilter] = useState('')
  const [exportFormat, setExportFormat] = useState<'CSV' | 'JSON' | 'XLSX' | 'MD'>('CSV')
  const [selFormat, setSelFormat] = useState<'CSV' | 'JSON' | 'XLSX'>('CSV')
  const [page, setPage] = useState(0)
  const [sampleCategoryFilter, setSampleCategoryFilter] = useState('__all')
  // null = dataset order; clicking a Questions header sorts within each category.
  const [sampleSort, setSampleSort] = useState<{ col: 'task' | 'result' | 'ttft' | 'tps' | 'tokens' | 'elapsed'; dir: 'asc' | 'desc' } | null>(null)
  const [depthResults, setDepthResults] = useState<api.DepthResult[]>([])
  const [editingNotes, setEditingNotes] = useState<number | null>(null)
  const [notesValue, setNotesValue] = useState('')
  const [showConversation, setShowConversation] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<number | null>(null)
  const [deleteTargets, setDeleteTargets] = useState<number[] | null>(null)
  const [resumeQueue, setResumeQueue] = useState<api.ResumeQueueEntry[]>([])
  const [retryMenuOpen, setRetryMenuOpen] = useState(false)
  const [retryMaxTokens, setRetryMaxTokens] = useState('')
  const [hiddenIds, setHiddenIds] = useState<Set<number>>(new Set())
  const [pendingDelete, setPendingDelete] = useState<PendingDelete | null>(null)
  const [pendingSeconds, setPendingSeconds] = useState(0)
  const pendingRef = useRef<PendingDelete | null>(null)
  // Master–detail split (xl only): persisted so the layout survives reloads.
  const SPLIT_STORAGE_KEY = 'benchmax-history-split'
  const [splitPct, setSplitPct] = useState<number>(() => {
    const v = Number(localStorage.getItem('benchmax-history-split'))
    return Number.isFinite(v) && v >= 25 && v <= 75 ? v : 45
  })
  const splitRef = useRef<HTMLDivElement>(null)
  const splitDraggingRef = useRef(false)
  const commitSplit = (value: number) => { setSplitPct(value); try { localStorage.setItem(SPLIT_STORAGE_KEY, String(value)) } catch { /* storage may be unavailable */ } }
  const onSplitPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    splitDraggingRef.current = true
    try { e.currentTarget.setPointerCapture(e.pointerId) } catch { /* jsdom / older browsers */ }
    e.preventDefault()
  }
  const onSplitPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!splitDraggingRef.current || !splitRef.current) return
    const rect = splitRef.current.getBoundingClientRect()
    if (!rect.width) return
    setSplitPct(Math.min(75, Math.max(25, Math.round(((e.clientX - rect.left) / rect.width) * 100))))
  }
  const endSplitDrag = () => {
    if (!splitDraggingRef.current) return
    splitDraggingRef.current = false
    commitSplit(splitPct)
  }
  const { toast } = useToast()

  // Benchmark meta (runtime_generated flag) for the retry button's disabled state.
  const [benchMetaMap, setBenchMetaMap] = useState<Record<string, { runtime_generated?: boolean }>>({})
  useEffect(() => {
    if (activeTab !== 'history') return
    api.getBenchmarks().then(d => {
      const m: Record<string, { runtime_generated?: boolean }> = {}
      ;(d.benchmarks || []).forEach(b => { m[b.name] = { runtime_generated: b.runtime_generated } })
      setBenchMetaMap(m)
    }).catch(() => { /* non-fatal — retry button just stays enabled-looking */ })
  }, [activeTab])

  // Rows staged for deletion stay hidden across loadRuns() refreshes until the
  // grace period flushes or the user undoes — filter once here so the whole
  // tab (stats, table, pagination, selection) sees the same set.
  const visibleRuns = useMemo(
    () => hiddenIds.size === 0 ? runs : runs.filter(r => !hiddenIds.has(r['Run ID'])),
    [runs, hiddenIds],
  )

  const sortedRuns = useMemo(() => {
    const sorted = [...visibleRuns].sort((a, b) => {
      const va = a[sortColumn as keyof api.HistoryEntry] ?? ''
      const vb = b[sortColumn as keyof api.HistoryEntry] ?? ''
      const numA = parseFloat(String(va).replace(/[^0-9.-]/g, ''))
      const numB = parseFloat(String(vb).replace(/[^0-9.-]/g, ''))
      if (!isNaN(numA) && !isNaN(numB)) return sortDir === 'asc' ? numA - numB : numB - numA
      return sortDir === 'asc' ? String(va).localeCompare(String(vb)) : String(vb).localeCompare(String(va))
    })
    return sorted
  }, [visibleRuns, sortColumn, sortDir])

  const filteredRuns = useMemo(() => {
    if (!historyFilter.trim()) return sortedRuns
    const q = historyFilter.toLowerCase()
    return sortedRuns.filter(r => (r.Model || '').toLowerCase().includes(q) || (r.Benchmark || '').toLowerCase().includes(q) || (r.Status || '').toLowerCase().includes(q))
  }, [sortedRuns, historyFilter])

  const totalPages = Math.max(1, Math.ceil(filteredRuns.length / PAGE_SIZE))
  const safePage = Math.min(page, totalPages - 1)
  const paginatedRuns = filteredRuns.slice(safePage * PAGE_SIZE, (safePage + 1) * PAGE_SIZE)
  useEffect(() => { setPage(0) }, [historyFilter])

  const mountedRef = useRef(true)
  useEffect(() => { return () => { mountedRef.current = false } }, [])
  const loadDetailsRunIdRef = useRef<number | null>(null)
  function handleSort(col: string) { if (sortColumn === col) setSortDir(d => d === 'asc' ? 'desc' : 'asc'); else { setSortColumn(col); setSortDir('asc') } }
  // Mount-load + reload on refreshKey bump + reload on switch-to-history,
  // via a single effect (the previous pair both fired on mount, double-fetching).
  const historyDidMountRef = useRef(false)
  useEffect(() => {
    const first = !historyDidMountRef.current
    historyDidMountRef.current = true
    if (first || activeTab === 'history') loadRuns()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab, historyRefreshKey])
  async function loadRuns(limit: number = 500) { try { setLoadError(null); const data = await api.loadHistory(limit); setRuns(data.runs || []); setHistoryTotal(data.total ?? (data.runs || []).length) } catch { setLoadError('Failed to load history') } }
  const loadResumeQueue = useCallback(async () => {
    try { const d = await api.getResumeQueue(); setResumeQueue(d.queue || []) } catch { setResumeQueue([]) }
  }, [])
  useEffect(() => {
    if (activeTab !== 'history') return
    // Skip the 4s poll while the tab is hidden (same policy as the run poller).
    const tick = () => { if (!document.hidden) loadResumeQueue() }
    tick()
    const id = setInterval(tick, 4000)
    return () => clearInterval(id)
  }, [activeTab, loadResumeQueue])

  // --- Pending deletion (8s grace + Undo / Delete now) -----------------------
  // The API call is deferred until the grace timer expires, the user confirms
  // ("Delete now"), another delete is staged (flushes this one), or the tab
  // unmounts. Undo just cancels the timer and unhides the rows.

  async function executePendingDelete(p: PendingDelete) {
    const gone = new Set(p.ids)
    try {
      if (p.kind === 'single') {
        const d = await api.deleteLeaderboardEntry(p.ids[0])
        setRuns(prev => prev.filter(r => r['Run ID'] !== p.ids[0]))
        // Selection/details were already detached at stage time if they pointed here.
        toast({ title: 'Run deleted', description: d.status || `Run ${p.ids[0]} removed`, variant: 'default' })
      } else if (p.kind === 'bulk') {
        const d = await api.deleteRuns(p.ids)
        setRuns(prev => prev.filter(r => !gone.has(r['Run ID'])))
        // Selection was already detached at stage time if it pointed here.
        setSelectedIds(prev => { const next = new Set(prev); p.ids.forEach(id => next.delete(id)); return next })
        anchorRef.current = null
        toast({ title: 'Runs deleted', description: d.status || `${p.ids.length} runs removed`, variant: 'default' })
      } else {
        const d = await api.clearAllHistory('CONFIRM')
        setRuns(d.history || [])
        setClearConfirm('')
        setSelectedRunId(null); setRunDetails(null); setDetailsLoading(false); setBatchSummary(null); setComparison(null); setDiffHtml('')
        setSelectedIds(new Set()); anchorRef.current = null
      }
      dispatch({ type: 'INCREMENT_HISTORY_REFRESH' })
    } catch (e: unknown) {
      toast({ title: 'Delete failed', description: errMsg(e), variant: 'error' })
    } finally {
      // Whether flushed or failed, drop the hidden marker — on failure the rows
      // reappear (they were never removed from `runs`), on success they're gone.
      setHiddenIds(prev => { const next = new Set(prev); p.ids.forEach(id => next.delete(id)); return next })
    }
  }

  function stagePendingDelete(kind: PendingDelete['kind'], ids: number[], snapshot: api.HistoryEntry[] | null) {
    // A new delete flushes the previous pending batch immediately so only one
    // grace window is ever open; ordering stays intuitive.
    const existing = pendingRef.current
    if (existing) {
      clearTimeout(existing.timer)
      pendingRef.current = null
      setPendingDelete(null)
      void executePendingDelete(existing)
    }
    const uniqueIds = [...new Set(ids)]
    const expiresAt = Date.now() + DELETE_GRACE_MS
    const timer = setTimeout(() => {
      const current = pendingRef.current
      if (!current) return
      pendingRef.current = null
      setPendingDelete(null)
      void executePendingDelete(current)
    }, DELETE_GRACE_MS)
    const pending: PendingDelete = { runs: snapshot, kind, ids: uniqueIds, timer, expiresAt }
    pendingRef.current = pending
    setPendingDelete(pending)
    setPendingSeconds(Math.ceil(DELETE_GRACE_MS / 1000))
    setHiddenIds(prev => { const next = new Set(prev); uniqueIds.forEach(id => next.add(id)); return next })
    // Hide-and-clear any selection/details pointing at the staged rows, like the old delete did.
    if (selectedRunId !== null && uniqueIds.includes(selectedRunId)) { setSelectedRunId(null); setRunDetails(null); setDetailsLoading(false) }
    setSelectedIds(prev => { const next = new Set(prev); uniqueIds.forEach(id => next.delete(id)); return next })
    if (anchorRef.current !== null && uniqueIds.includes(anchorRef.current)) anchorRef.current = null
  }

  function undoPendingDelete() {
    const p = pendingRef.current
    if (!p) return
    clearTimeout(p.timer)
    pendingRef.current = null
    setPendingDelete(null)
    setHiddenIds(prev => { const next = new Set(prev); p.ids.forEach(id => next.delete(id)); return next })
    toast({ title: 'Delete cancelled', variant: 'default' })
  }

  function flushPendingDeleteNow() {
    const p = pendingRef.current
    if (!p) return
    clearTimeout(p.timer)
    pendingRef.current = null
    setPendingDelete(null)
    void executePendingDelete(p)
  }

  // Countdown ticker for the banner (1s resolution). The setTimeout above is
  // the source of truth for the flush; this only updates the label.
  useEffect(() => {
    if (!pendingDelete) return
    const iv = setInterval(() => {
      setPendingSeconds(Math.max(0, Math.ceil((pendingDelete.expiresAt - Date.now()) / 1000)))
    }, 1000)
    return () => clearInterval(iv)
  }, [pendingDelete])

  // Switching tabs unmounts this component — flush rather than silently drop
  // the confirmed deletion.
  useEffect(() => {
    return () => {
      const p = pendingRef.current
      if (p) { clearTimeout(p.timer); pendingRef.current = null; void executePendingDelete(p) }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  async function handleResume(runId: number) {
    setLoadError(null)
    try {
      const res = await api.resumeRun(runId, {})
      const status = res.status || ''
      // The endpoint returns "Run <id> …" only for accepted resumes; refusals
      // ("Cannot resume …", "Run not found.") never carry that prefix. Match
      // the whole prefix (including the id) rather than sniffing substrings.
      const accepted = /^Run\s+(\d+)\b/.exec(status)
      const queued = /\bqueued\b/i.test(status)
      if (accepted && Number(accepted[1]) === runId) {
        toast({ title: queued ? 'Queued' : 'Resumed', description: status, variant: 'success' })
        // Point the Run tab at the resumed run immediately — queued (PENDING)
        // resumes are absent from poll's active_runs, so adoption can't find them.
        dispatch({ type: 'SET_ACTIVE_RUN_ID', payload: runId })
        // A resumed batch names its (short) batch id in the status text; clear
        // any batch left over from a previously selected run otherwise.
        const batchMatch = /\bbatch\s+([0-9a-fA-F-]{8})\b/i.exec(status)
        dispatch({ type: 'SET_ACTIVE_BATCH_ID', payload: batchMatch ? batchMatch[1] : null })
      } else {
        toast({ title: 'Resume failed', description: res.status, variant: 'error' })
      }
      loadRuns()
      loadResumeQueue()
    } catch {
      setLoadError('Failed to resume')
      toast({ title: 'Resume failed', description: 'Unexpected error', variant: 'error' })
    }
  }
  async function handleCancelQueued(runId: number) {
    try {
      const res = await api.cancelResume(runId)
      toast({ title: 'Cancelled', description: res.status, variant: 'success' })
      loadResumeQueue()
      loadRuns()
    } catch (e: unknown) {
      toast({ title: 'Cannot cancel', description: errMsg(e, 'Run is not queued.'), variant: 'error' })
      loadResumeQueue()
    }
  }
  async function handleMoveQueued(runId: number, direction: 'up' | 'down') {
    try {
      await api.moveQueuedResume(runId, direction)
      loadResumeQueue()
    } catch (e: unknown) {
      toast({ title: 'Cannot move', description: errMsg(e, 'Unknown error.'), variant: 'error' })
      loadResumeQueue()
    }
  }

  async function handleRetryFailed(runId: number, failedCount: number, failureType?: api.FailureType) {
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
      loadRuns()
      dispatch({ type: 'INCREMENT_HISTORY_REFRESH' })
    } catch (e: unknown) {
      toast({ title: 'Retry failed', description: errMsg(e), variant: 'error' })
    } finally {
      setRetryBusy(false)
    }
  }
  const stats = useMemo(() => {
    const total = filteredRuns.length
    const completed = filteredRuns.filter(r => r.Status === 'COMPLETED').length
    const totalTokens = filteredRuns.reduce((sum, r) => sum + (r['Total Tokens'] || 0), 0)
    const benchmarks = [...new Set(filteredRuns.map(r => r.Benchmark))]
    const models = [...new Set(filteredRuns.map(r => r.Model))]
    let bestAcc = 0, bestModel = '—', bestBench = '—', bestRunId: number | string = '—'
    for (const r of filteredRuns) { const acc = parseFloat((r.Accuracy || '0%').replace(/[^0-9.-]/g, '')); if (!isNaN(acc) && acc > bestAcc) { bestAcc = acc; bestModel = r.Model; bestBench = r.Benchmark; bestRunId = r['Run ID'] } }
    return { total_runs: total, completed_runs: completed, total_tokens_generated: totalTokens, benchmarks_run: benchmarks, models_tested: models, best_accuracy: { model: bestModel, benchmark: bestBench, accuracy: bestAcc || '—', run_id: bestRunId } }
  }, [filteredRuns])

  // Only modifier keys are read, so keyboard activation can share this handler.
  function handleRowClick(e: React.MouseEvent | React.KeyboardEvent, runId: number, globalIndex: number) {
    // Ctrl/Cmd+click: toggle one row. Shift+click: range from anchor.
    if (e.ctrlKey || e.metaKey) {
      setSelectedIds(prev => {
        const next = new Set(prev)
        if (next.has(runId)) next.delete(runId); else next.add(runId)
        return next
      })
      anchorRef.current = runId
      loadDetails(runId)
      return
    }
    if (e.shiftKey && anchorRef.current !== null) {
      const ids = filteredRuns.map(r => r['Run ID'])
      const a = ids.indexOf(anchorRef.current)
      const b = globalIndex
      if (a !== -1 && b !== -1) {
        const [lo, hi] = a < b ? [a, b] : [b, a]
        setSelectedIds(new Set(ids.slice(lo, hi + 1)))
        loadDetails(runId)
        return
      }
    }
    setSelectedIds(new Set([runId]))
    anchorRef.current = runId
    loadDetails(runId)
  }

  function toggleOne(runId: number) {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(runId)) next.delete(runId); else next.add(runId)
      return next
    })
    anchorRef.current = runId
  }

  function toggleAllOnPage() {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (paginatedRuns.every(r => next.has(r['Run ID']))) paginatedRuns.forEach(r => next.delete(r['Run ID']))
      else paginatedRuns.forEach(r => next.add(r['Run ID']))
      return next
    })
  }

  async function copyText(t: string) {
    try { await navigator.clipboard.writeText(t); toast({ title: 'Copied', variant: 'default' }) }
    catch { toast({ title: 'Copy failed', description: 'Clipboard blocked', variant: 'error' }) }
  }

  async function copyCard(runId: number) {
    try { const c = await api.loadTrustedCard(runId); await copyText(c.text) }
    catch { toast({ title: 'Card failed', description: `Could not build card for #${runId}`, variant: 'error' }) }
  }

  async function copySelectedCards() {
    const ids = [...selectedIds].sort((a, b) => a - b)
    if (!ids.length) return
    try {
      const cards = await Promise.all(ids.map(id => api.loadTrustedCard(id)))
      await copyText(cards.map(c => c.text).join('\n\n'))
    } catch { toast({ title: 'Card failed', description: 'Could not build cards', variant: 'error' }) }
  }

  function compareSelected() {
    const ids = [...selectedIds].sort((a, b) => a - b).join(',')
    if (!ids) return
    setCompareIds(ids)
    setLoadError(null)
    api.loadComparison(ids).then(d => { if (mountedRef.current) setComparison(d) }).catch(() => setLoadError('Failed to compare'))
  }

  async function loadDetails(runId: number, loadAll = false) {
    loadDetailsRunIdRef.current = runId
    setRetryMenuOpen(false)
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
    } catch { setLoadError('Failed to load run details') } finally {
      if (mountedRef.current && loadDetailsRunIdRef.current === runId) setDetailsLoading(false)
    }
  }
  async function saveNotes(runId: number) {
    if (notesSaving) return
    setNotesSaving(true)
    try { await api.updateRunNotes(runId, notesValue); setEditingNotes(null); setRuns(prev => prev.map(r => r['Run ID']===runId ? { ...r, Notes: notesValue }: r)); toast({ title: 'Notes saved', variant: 'default' }) } catch { toast({ title: 'Failed to save notes', variant: 'error' }) } finally { setNotesSaving(false) }
  }
  function beginEditNotes(runId: number) {
    const r = runs.find(x => x['Run ID'] === runId)
    setEditingNotes(runId)
    setNotesValue(!r?.Notes || r.Notes === '—' ? '' : r.Notes)
  }
  async function handleDiff() {
    if (!selectedRunId || !selectedTask || diffBusy) return
    setLoadError(null); setDiffAttempted(true); setDiffBusy(true)
    try {
      const data = await api.getDiff(selectedRunId, selectedTask)
      if (mountedRef.current) setDiffHtml(data.html || '')
    } catch { setLoadError('Failed to generate diff') } finally { setDiffBusy(false) }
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

  async function handleRescoreClick() {
    if (selectedRunId === null || rescoreBusy) return
    setRescoreBusy(true)
    setRescorePreview(null)
    try {
      const preview = await api.getRescorePreview(selectedRunId)
      if (!mountedRef.current) return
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
    setRescoreBusy(true)
    setRescoreOpen(false)
    try {
      const res = await api.rescoreRun(selectedRunId, { dry_run: rescoreDryRun })
      toast({
        title: rescoreDryRun ? 'Rescore dry run complete' : 'Rescore complete',
        description: `${res.changed} changed / ${res.scored} scored${res.dry_run ? ' (dry run — nothing saved)' : ''}.`,
        variant: 'success',
      })
      await loadDetails(selectedRunId)
      dispatch({ type: 'INCREMENT_HISTORY_REFRESH' })
    } catch (e: unknown) {
      toast({ title: 'Rescore failed', description: errMsg(e), variant: 'error' })
    } finally {
      setRescoreBusy(false)
    }
  }

  useEffect(()=>{ setShowConversation(false)}, [selectedTask])
  async function loadBatch(id?: string){ const bid=(id || batchId).trim(); if(!bid) return; if(id) setBatchId(bid); setLoadError(null); try{ const d=await api.loadBatchSummary(bid); if(mountedRef.current){ setBatchSummary(d); setTimeout(()=>{ document.querySelector('#batch-summary')?.scrollIntoView({ behavior:'smooth', block:'center'})},100)} }catch{ setLoadError('Failed to load batch') } }
  async function handleCompare(){ if(!compareIds.trim()) return; setLoadError(null); try{ const d=await api.loadComparison(compareIds); if(mountedRef.current) setComparison(d)}catch{ setLoadError('Failed to compare') } }
  async function handleClear(){ setLoadError(null); const snapshot = runs; stagePendingDelete('clear', snapshot.map(r => r['Run ID']), snapshot); setClearConfirm('') }
  function handleExportRun() {
    if (selectedRunId === null) return
    setExportBusy(true)
    api.downloadAuthorized(
      exportFormat === 'MD' ? `/export/runs/${selectedRunId}/markdown` : `/export/runs/${selectedRunId}?format=${exportFormat}`,
      exportFormat === 'MD' ? `run_${selectedRunId}.md` : `run_${selectedRunId}.${exportFormat === 'XLSX' ? 'xlsx' : exportFormat.toLowerCase()}`,
    ).catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
      .finally(() => setExportBusy(false))
  }
  function handleExportComparison() {
    api.downloadAuthorized(
      `/export/comparison?run_ids=${encodeURIComponent(compareIds)}&format=${exportFormat === 'MD' ? 'CSV' : exportFormat}`,
      `comparison.${exportFormat === 'XLSX' ? 'xlsx' : exportFormat === 'MD' ? 'csv' : exportFormat.toLowerCase()}`,
    ).catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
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

  function handleSampleSort(col: NonNullable<typeof sampleSort>['col']) {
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

  const comparisonData = useMemo(() => {
    if (!comparison) return null
    // Merge the three frames by Run ID into one dense table.
    const byId = new Map<string, api.ComparisonRow>()
    const mergeRows = (rows?: api.ComparisonRow[]) => (rows ?? []).forEach(r => {
      const key = String(r?.['Run ID'] ?? r?.Run ?? '')
      byId.set(key, { ...(byId.get(key) ?? {}), ...r })
    })
    mergeRows(comparison.accuracy)
    mergeRows(comparison.latency)
    mergeRows(comparison.tokens)
    return [...byId.values()]
  }, [comparison])

  function handleDeleteRun(runId:number){
    const snapshot = runs.find(r => r['Run ID'] === runId) || null
    stagePendingDelete('single', [runId], snapshot ? [snapshot] : null)
    setDeleteTarget(null)
  }

  function handleDeleteRuns(ids:number[]){
    const gone = new Set(ids)
    const snapshot = runs.filter(r => gone.has(r['Run ID']))
    stagePendingDelete('bulk', ids, snapshot)
    setDeleteTargets(null)
  }

  // Retry-failed action state for the details header.
  const selectedRun = useMemo(() => visibleRuns.find(r => r['Run ID'] === selectedRunId) || null, [visibleRuns, selectedRunId])
  const failedCount = runDetails?.failed_tasks?.length ?? 0
  const failureBreakdown = runDetails?.failure_breakdown
  const failureTotal = runDetails?.failure_total ?? failedCount
  const RETRY_TERMINAL = ['COMPLETED', 'ERROR', 'FAILED', 'HALTED']
  const retryBenchName = runDetails?.benchmark_name || selectedRun?.Benchmark || ''
  const retryRuntimeGenerated = !!retryBenchName && !!benchMetaMap[retryBenchName]?.runtime_generated
  const canRetry = failedCount > 0 && !!selectedRun && RETRY_TERMINAL.includes(selectedRun.Status)
  // Rescore only makes sense once a run has stopped changing. A run still
  // RUNNING/PENDING/PAUSED would be re-graded against a moving result set.
  const RESCORE_TERMINAL = ['COMPLETED', 'FAILED', 'HALTED']
  const canRescore = !!selectedRun && RESCORE_TERMINAL.includes(selectedRun.Status)

  return (
    <div className="space-y-5 max-w-[1680px] w-full">
      {/* stats — compact strip (label + number on one line) so the runs list gets the height */}
      <HistoryStatsStrip stats={stats} />

      {loadError && <div className="rounded-lg border border-red-200 bg-red-50 text-red-700 dark:bg-red-950/30 dark:text-red-300 dark:border-red-900 px-3 py-2 text-xs">{loadError}</div>}

      {/* master–detail: the run list drives a persistent analysis pane on the right */}
      <div
        ref={splitRef}
        className="grid grid-cols-1 xl:grid-cols-[minmax(0,var(--split-left))_6px_minmax(0,1fr)] gap-0 xl:gap-5 items-start"
        style={{ '--split-left': `${splitPct}%` } as React.CSSProperties}
      >
      <div className="space-y-4 min-w-0">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="text-sm font-semibold tracking-tight">All runs</h2>
        <Badge variant="outline" className="font-mono">{filteredRuns.length}/{visibleRuns.length}</Badge>
        <div className="ml-auto flex gap-2 items-center">
          <ExportFormatSelect value={exportFormat} onChange={setExportFormat} />
          <Button variant="outline" size="sm" onClick={() =>
            api.downloadAuthorized(
              exportFormat === 'MD' ? '/export/history/markdown' : `/export/history?format=${exportFormat}`,
              exportFormat === 'MD' ? 'all_history.md' : `all_history.${exportFormat === 'XLSX' ? 'xlsx' : exportFormat.toLowerCase()}`,
            ).catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
          }>Export all</Button>
          <Button variant="outline" size="sm" onClick={() => loadRuns()}>Refresh</Button>
        </div>
      </div>

      <div className="flex gap-3 items-center">
        <div className="relative w-full max-w-sm">
          <Input placeholder="Filter by model, benchmark or status…" value={historyFilter} onChange={e=>setHistoryFilter(e.target.value)} className="h-8 text-xs pr-8" />
          {historyFilter && (
            <button
              type="button" aria-label="Clear filter" title="Clear filter"
              onClick={()=>setHistoryFilter('')}
              className="absolute right-1 top-1/2 -translate-y-1/2 rounded p-1 text-muted-foreground hover:text-foreground hover:bg-muted"
            >✕</button>
          )}
        </div>
        <span className="text-xs text-muted-foreground hidden sm:inline">{filteredRuns.length} shown · {PAGE_SIZE}/page<Hint text="Ctrl+click toggles a run, Shift+click selects a range." /></span>
        {historyTotal > runs.length && (
          <button type="button" onClick={() => loadRuns(0)} className="text-xs text-primary hover:underline">
            Load all {historyTotal} runs
          </button>
        )}
      </div>
      {selectedIds.size > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs">
          <Badge variant="outline" className="font-mono">{selectedIds.size} selected</Badge>
          <Button variant="outline" size="xs" onClick={compareSelected}>Compare selected</Button>
          <Button variant="outline" size="xs" onClick={copySelectedCards}>Copy {selectedIds.size > 1 ? `${selectedIds.size} cards` : 'card'}</Button>
          <ExportFormatSelect
            compact value={selFormat} onChange={setSelFormat}
            formats={[{ value: 'CSV', label: 'CSV' }, { value: 'JSON', label: 'JSON' }, { value: 'XLSX', label: 'Excel' }]}
            ariaLabel="Selected export format"
          />
          <Button variant="outline" size="xs" onClick={() =>
            api.downloadAuthorized(
              `/export/selected?run_ids=${[...selectedIds].sort((a, b) => a - b).join(',')}&format=${selFormat}`,
              `selected_runs.${selFormat === 'XLSX' ? 'xlsx' : selFormat.toLowerCase()}`,
            ).catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
          }>Export selected</Button>
          <Button variant="destructive" size="xs" onClick={() => setDeleteTargets([...selectedIds].sort((a,b)=>a-b))}>Delete</Button>
          <Button variant="ghost" size="xs" onClick={() => { setSelectedIds(new Set()); anchorRef.current = null }}>Clear</Button>
        </div>
      )}

      {resumeQueue.length > 0 && (
        <ResumeQueueBanner queue={resumeQueue} onMove={handleMoveQueued} onCancel={handleCancelQueued} />
      )}

      <RunsList
        runs={paginatedRuns}
        totalRuns={filteredRuns.length}
        selectedIds={selectedIds}
        selectedRunId={selectedRunId}
        sortColumn={sortColumn}
        sortDir={sortDir}
        onSort={handleSort}
        onRowClick={handleRowClick}
        onToggleOne={toggleOne}
        onToggleAll={toggleAllOnPage}
        onRerun={onRerun}
        onResume={handleResume}
        onDelete={setDeleteTarget}
        onLoadBatch={loadBatch}
        notes={{
          editingId: editingNotes,
          value: notesValue,
          saving: notesSaving,
          onChange: setNotesValue,
          onSave: saveNotes,
          onEdit: beginEditNotes,
          onCancel: () => setEditingNotes(null),
        }}
        page={safePage}
        totalPages={totalPages}
        onPrevious={() => setPage(p => p - 1)}
        onNext={() => setPage(p => p + 1)}
        historyFilter={historyFilter}
      />

      </div>{/* ── end left column: master list ── */}

      {/* drag handle: resize the master list vs. the analysis pane (xl only) */}
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize run list and analysis pane"
        aria-valuenow={splitPct}
        aria-valuemin={25}
        aria-valuemax={75}
        tabIndex={0}
        title="Drag to resize · double-click to reset"
        onPointerDown={onSplitPointerDown}
        onPointerMove={onSplitPointerMove}
        onPointerUp={endSplitDrag}
        onPointerCancel={endSplitDrag}
        onDoubleClick={() => commitSplit(45)}
        onKeyDown={e => {
          if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return
          e.preventDefault()
          commitSplit(Math.min(75, Math.max(25, splitPct + (e.key === 'ArrowLeft' ? -2 : 2))))
        }}
        className="hidden xl:flex self-stretch min-h-[60vh] cursor-col-resize touch-none items-center justify-center rounded-full hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
      >
        <div aria-hidden className="h-16 w-1 rounded-full bg-border" />
      </div>

      {/* ── right column: persistent analysis pane ── */}
      <aside className="space-y-4 min-w-0 xl:sticky xl:top-[4.5rem] xl:max-h-[calc(100vh-6rem)] xl:overflow-y-auto xl:pr-1" aria-label="Run details">
        {!runDetails && (
          detailsLoading ? (
            <div className="space-y-4" aria-busy="true" aria-label="Loading run details">
              <SkeletonCard />
              <SkeletonCard />
            </div>
          ) : (
            <Card>
              <CardHeader><CardTitle className="text-sm">Run analysis</CardTitle></CardHeader>
              <CardContent className="h-48"><ChartEmpty message="Select a run from the list to see its full analysis." className="h-full" /></CardContent>
            </Card>
          )
        )}

      {runDetails && (
        <div className="space-y-4">
          <Card>
            <RunDetailsHeader
              runDetails={runDetails}
              selectedRunId={selectedRunId}
              canRetry={canRetry}
              canRescore={canRescore}
              retryBusy={retryBusy}
              rescoreBusy={rescoreBusy}
              retryRuntimeGenerated={retryRuntimeGenerated}
              retryBenchName={retryBenchName}
              failedCount={failedCount}
              failureBreakdown={failureBreakdown}
              failureTotal={failureTotal}
              retryMenuOpen={retryMenuOpen}
              onRetryMenuOpenChange={setRetryMenuOpen}
              retryMaxTokens={retryMaxTokens}
              onRetryMaxTokensChange={setRetryMaxTokens}
              onRetry={(failureType) => { if (selectedRunId !== null) void handleRetryFailed(selectedRunId, failedCount, failureType) }}
              onRescoreClick={handleRescoreClick}
              onCopyCard={copyCard}
            />
            <CardContent className="space-y-4">
              <RunSummaryCard
                summaryPairs={summaryPairs}
                exportFormat={exportFormat}
                onExportFormatChange={setExportFormat}
                exportBusy={exportBusy}
                onExport={handleExportRun}
              />

              <QuestionsTable
                runDetails={runDetails}
                sampleGroups={sampleGroups}
                visibleSampleGroups={visibleSampleGroups}
                sampleCategoryFilter={sampleCategoryFilter}
                onCategoryFilterChange={setSampleCategoryFilter}
                sampleSort={sampleSort}
                onSampleSort={handleSampleSort}
                sampleColumnFlags={sampleColumnFlags}
                sampleColumnCount={sampleColumnCount}
                detailsLoading={detailsLoading}
                onLoadAllSamples={() => { if (selectedRunId !== null) void loadDetails(selectedRunId, true) }}
                onInspect={handleInspect}
              />

              <DiffPanel
                samples={runDetails.samples}
                selectedTask={selectedTask}
                onTaskChange={setSelectedTask}
                onGenerate={handleDiff}
                diffBusy={diffBusy}
                diffHtml={diffHtml}
                diffAttempted={diffAttempted}
                onClose={() => { setDiffHtml(''); setDiffAttempted(false) }}
              />

              <ConversationPanel
                conversation={conversation}
                selectedTask={selectedTask}
                showConversation={showConversation}
                onToggle={() => setShowConversation(v => !v)}
              />

              {selectedRunId !== null && <RunTelemetryCharts runId={selectedRunId} />}

              <RunChartsGrid
                runDetails={runDetails}
                tokenStats={tokenStats}
                ttftAvg={ttftAvg}
                tpsAvg={tpsAvg}
                depthData={depthData}
              />
            </CardContent>
          </Card>
        </div>
      )}

      <BatchSummaryPanel
        batchId={batchId}
        onBatchIdChange={setBatchId}
        onLoad={() => loadBatch()}
        summary={batchSummary}
      />

      <ComparisonPanel
        compareIds={compareIds}
        onCompareIdsChange={setCompareIds}
        onCompare={handleCompare}
        comparison={comparison}
        comparisonData={comparisonData}
        exportFormat={exportFormat}
        onExport={handleExportComparison}
      />

      <DangerZone
        clearConfirm={clearConfirm}
        onClearConfirmChange={setClearConfirm}
        onClear={handleClear}
      />
      </aside>
      </div>{/* ── end master–detail grid ── */}

      <ConfirmDialog open={deleteTarget!==null} onOpenChange={o=>{ if(!o) setDeleteTarget(null)}} onConfirm={()=>{ if(deleteTarget!==null) handleDeleteRun(deleteTarget)}} title="Delete run" description={`Delete run #${deleteTarget}? It will be removed after an 8-second grace period — you can undo from the banner.`} confirmText="Delete" />
      <ConfirmDialog open={deleteTargets!==null} onOpenChange={o=>{ if(!o) setDeleteTargets(null)}} onConfirm={()=>{ if(deleteTargets!==null) handleDeleteRuns(deleteTargets)}} title={`Delete ${deleteTargets?.length || 0} runs`} description={`Delete runs ${deleteTargets?.join(', ')}? They will be removed after an 8-second grace period — you can undo from the banner.`} confirmText="Delete" />

      <RescoreDialog
        open={rescoreOpen}
        onOpenChange={setRescoreOpen}
        preview={rescorePreview}
        dryRun={rescoreDryRun}
        onDryRunChange={setRescoreDryRun}
        onConfirm={confirmRescore}
        busy={rescoreBusy}
      />

      <SampleInspectorDrawer
        open={inspected !== null}
        onOpenChange={o => {
          if (!o) {
            inspectSeqRef.current++
            setInspected(null)
            setInspectError('')
            setInspectLoading(false)
          }
        }}
        sample={inspected?.sample}
        meta={inspected?.meta ?? null}
        loading={inspectLoading}
        error={inspectError || undefined}
      />

      {pendingDelete && (
        <PendingDeleteBar
          kind={pendingDelete.kind}
          count={pendingDelete.ids.length}
          seconds={pendingSeconds}
          onUndo={undoPendingDelete}
          onDeleteNow={flushPendingDeleteNow}
        />
      )}
    </div>
  )
}
