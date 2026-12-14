import { useState, useEffect, useMemo, useRef, Fragment, useCallback } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useToast } from '@/components/ui/toast-provider'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { CopyButton } from '@/components/ui/copy-button'
import { Hint } from '@/components/ui/hint'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { SampleInspectorDrawer } from '@/components/SampleInspectorDrawer'
import { SkeletonCard } from '@/components/Skeleton'
import { TurnCharts, ConversationViewer } from '@/components/TurnCharts'
import { RunTelemetryCharts } from '@/components/RunTelemetryCharts'
import * as api from '@/lib/api'
import DOMPurify from 'dompurify'
import { useAppDispatch, useAppSelector } from '@/lib/context'
import { BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, Cell, ReferenceLine, Legend } from 'recharts'
import ChartEmpty from '@/components/ui/chart-empty'
import ExportFormatSelect from '@/components/ui/export-format-select'
import { REDUCED_MOTION } from '@/lib/motion'
import type { TurnMessage } from '@/lib/api'

const PAGE_SIZE = 25
const DELETE_GRACE_MS = 8000

const fmtMetric = (v: unknown, digits = 1) =>
  v === undefined || v === null || Number.isNaN(Number(v)) ? '—' : Number(v).toFixed(digits)
const intMetric = (v: unknown) =>
  v === undefined || v === null ? '—' : Number(v).toLocaleString()
// Accuracy is the one number people scan the run list for — color it by band so
// a 91% run and a 4% run never look the same at a glance.
const accuracyTone = (acc?: string | null): string => {
  const n = parseFloat(String(acc ?? '').replace(/[^0-9.-]/g, ''))
  if (Number.isNaN(n)) return 'text-muted-foreground'
  return n >= 80 ? 'text-emerald-600 dark:text-emerald-400'
    : n >= 50 ? 'text-amber-600 dark:text-amber-400'
    : 'text-red-600 dark:text-red-400'
}
const pctTone = (pct: number): string => pct >= 80 ? 'bg-emerald-500' : pct >= 50 ? 'bg-amber-500' : 'bg-red-500'
// Tokens for one sample: the stored API count when present, else the phase split.
const sampleTokens = (s: { Tokens?: number; Thinking?: number; Response?: number }): number =>
  s.Tokens ?? ((s.Thinking || 0) + (s.Response || 0))

// Run summaries arrive as "Title\nKey: value | Key: value\n..." text. Split
// them into a title + key/value pairs so the pane can render a scannable grid
// instead of one wall of pre-wrapped text.
function parseSummary(summary: string): { title?: string; pairs: [string, string][] } {
  const pairs: [string, string][] = []
  let title: string | undefined
  for (const line of summary.trim().split('\n').filter(Boolean)) {
    for (const chunk of line.split(' | ')) {
      const idx = chunk.indexOf(': ')
      if (idx > 0) pairs.push([chunk.slice(0, idx), chunk.slice(idx + 2)])
      else if (!title) title = chunk
      else pairs.push(['', chunk])
    }
  }
  return { title, pairs }
}
// fetchJson throws Error("HTTP <status>: <detail>"); keep that text in toasts.
const errMsg = (e: unknown, fallback = 'Unexpected error') =>
  e instanceof Error ? (e.message || fallback) : (typeof e === 'string' && e ? e : fallback)

// Order/labels for the retry-by-failure-type menu. Keys must match
// backend.ops.failures.FAILURE_TYPES; zero-count buckets render disabled.
const RETRY_FAILURE_LABELS: { key: api.FailureType; label: string }[] = [
  { key: 'repetition', label: 'Repetition detected' },
  { key: 'skipped', label: 'Docker skipped' },
  { key: 'wrong_answer', label: 'Wrong answer' },
  { key: 'no_answer', label: 'No answer' },
  { key: 'extraction', label: 'Extraction failed' },
  { key: 'execution', label: 'Execution failed' },
  { key: 'other', label: 'Other' },
]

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
  const retryMenuRef = useRef<HTMLDivElement>(null)
  const retryTriggerRef = useRef<HTMLButtonElement>(null)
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
  const RESUMMABLE = ['PAUSED', 'HALTED', 'ERROR']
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
  // The failure-type picker is a hand-built menu (no radix dropdown dependency).
  // Give it the keyboard/outside-click behaviour a role="menu" promises.
  useEffect(() => {
    if (!retryMenuOpen) return
    const menu = retryMenuRef.current
    if (!menu) return
    const items = () => Array.from(menu.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')).filter(el => !el.disabled)
    ;(items()[0] ?? menu).focus()
    const onPointerDown = (e: Event) => {
      const target = e.target as Node
      if (menu.contains(target) || retryTriggerRef.current?.contains(target)) return
      setRetryMenuOpen(false)
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      setRetryMenuOpen(false)
      retryTriggerRef.current?.focus()
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [retryMenuOpen])

  // Roving focus: arrows/Home/End move between enabled items of the open menu.
  function handleRetryMenuKeys(e: React.KeyboardEvent<HTMLDivElement>) {
    if ((e.target as HTMLElement).tagName === 'INPUT') return
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return
    const menu = retryMenuRef.current
    if (!menu) return
    const items = Array.from(menu.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')).filter(el => !el.disabled)
    if (!items.length) return
    e.preventDefault()
    const current = items.indexOf(document.activeElement as HTMLButtonElement)
    const next = e.key === 'Home' ? 0
      : e.key === 'End' ? items.length - 1
      : e.key === 'ArrowDown' ? (current < 0 ? 0 : (current + 1) % items.length)
      : (current < 0 ? items.length - 1 : (current - 1 + items.length) % items.length)
    items[next].focus()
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

  const batchSummaryData = batchSummary as Record<string, unknown> | null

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
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2">
        {[
          { label:'Total runs', value: stats.total_runs, title: `${stats.total_runs} runs match the current filter` },
          { label:'Completed', value: stats.completed_runs, title: `${stats.completed_runs} completed runs` },
          { label:'Total tokens', value: (stats.total_tokens_generated||0).toLocaleString(), title: 'Generated tokens across the filtered runs' },
          { label:'Benchmarks', value: (stats.benchmarks_run||[]).length, title: (stats.benchmarks_run||[]).join(', ') || 'No benchmarks' },
          { label:'Models', value: (stats.models_tested||[]).length, title: (stats.models_tested||[]).join(', ') || 'No models' },
          { label:'Best accuracy', value: stats.best_accuracy?.accuracy==='—' ? '—' : `${stats.best_accuracy?.accuracy}%`, sub: stats.best_accuracy?.accuracy==='—' ? undefined : `#${stats.best_accuracy?.run_id} · ${stats.best_accuracy?.benchmark}`, title: stats.best_accuracy?.accuracy==='—' ? undefined : `Run #${stats.best_accuracy?.run_id} · ${stats.best_accuracy?.benchmark} · ${stats.best_accuracy?.model} (max over the filtered runs)` },
        ].map((s: { label: string; value: string | number; sub?: string; title?: string })=>(
          <div key={s.label} className="rounded-lg border bg-card px-3 py-2 min-w-0" title={s.title}>
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-[10px] tracking-widest uppercase text-muted-foreground font-semibold truncate">{s.label}</span>
              <span className="font-mono text-sm font-semibold whitespace-nowrap">{s.value}</span>
            </div>
            {s.sub && <div className="text-[10px] text-muted-foreground truncate mt-0.5" title={s.sub}>{s.sub}</div>}
          </div>
        ))}
      </div>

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
        <Card className="border-amber-400/50 dark:border-amber-700 bg-amber-50/50 dark:bg-amber-950/20">
          <CardContent className="p-3 flex flex-wrap items-center gap-2 text-xs">
            <span aria-hidden className="text-sm">⏳</span>
            <span className="font-semibold text-amber-800 dark:text-amber-400">Queued to run</span>
            <span className="text-muted-foreground">starts one at a time, automatically, when the active run finishes — ↑↓ to reorder:</span>
            {resumeQueue.map((q, i) => (
              <span key={q.run_id} className="inline-flex items-center gap-1.5 rounded-full border border-amber-300 dark:border-amber-800 bg-card pl-2 pr-1 py-0.5 text-[11px] font-semibold">
                <span className="font-mono text-muted-foreground">#{q.position}</span>
                <span>#{q.run_id} {q.benchmark_name}</span>
                <span className="text-muted-foreground font-mono max-w-[150px] truncate" title={q.model_name}>{q.model_name}</span>
                <button type="button" aria-label={`Move run ${q.run_id} up`} title="Start sooner" disabled={i === 0} onClick={() => handleMoveQueued(q.run_id, 'up')} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↑</button>
                <button type="button" aria-label={`Move run ${q.run_id} down`} title="Start later" disabled={i === resumeQueue.length - 1} onClick={() => handleMoveQueued(q.run_id, 'down')} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↓</button>
                <button type="button" aria-label={`Cancel queued run ${q.run_id}`} title="Cancel — never auto-start" onClick={() => handleCancelQueued(q.run_id)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-red-600 hover:bg-muted">✕</button>
              </span>
            ))}
          </CardContent>
        </Card>
      )}

      <Card className="overflow-hidden">
        {/* master list header: select-all + sort (no table chrome — two-line rows, never scroll sideways) */}
        <div className="sticky top-0 z-10 backdrop-blur bg-muted/70 border-b flex items-center gap-1.5 px-3 py-2 text-[10px] tracking-widest uppercase text-muted-foreground">
          <input
            type="checkbox"
            className="mr-1.5"
            aria-label="Select all runs on this page"
            checked={paginatedRuns.length > 0 && paginatedRuns.every(r => selectedIds.has(r['Run ID']))}
            onChange={e => {
              e.stopPropagation()
              setSelectedIds(prev => {
                const next = new Set(prev)
                if (paginatedRuns.every(r => next.has(r['Run ID']))) paginatedRuns.forEach(r => next.delete(r['Run ID']))
                else paginatedRuns.forEach(r => next.add(r['Run ID']))
                return next
              })
            }}
          />
          <span className="ml-1.5 normal-case tracking-normal text-muted-foreground/60">Sort</span>
          {[
            { k: 'Run ID', label: 'Run' },
            { k: 'Model', label: 'Model' },
            { k: 'Benchmark', label: 'Benchmark' },
            { k: 'Status', label: 'Status' },
            { k: 'Accuracy', label: 'Accuracy' },
          ].map(col => (
            <button
              key={col.k} type="button" onClick={() => handleSort(col.k)}
              aria-pressed={sortColumn === col.k}
              title={`Sort by ${col.label}`}
              className={`px-1.5 py-1 rounded transition-colors whitespace-nowrap ${sortColumn === col.k ? 'text-foreground bg-muted' : 'hover:text-foreground hover:bg-muted'}`}
            >
              {col.label}{sortColumn === col.k && <span className="ml-1 text-primary">{sortDir === 'asc' ? '▲' : '▼'}</span>}
            </button>
          ))}
        </div>
        <CardContent className="p-0 overflow-y-auto max-h-[560px]">
          <div className="divide-y divide-border/60">
            {paginatedRuns.map((r, i) => {
              const statusDot = r.Status === 'COMPLETED' ? 'bg-emerald-500' : r.Status === 'ERROR' || r.Status === 'FAILED' ? 'bg-red-500' : r.Status === 'RUNNING' ? 'bg-amber-500 animate-pulse' : 'bg-zinc-400'
              const statusBadge: 'success' | 'danger' | 'warning' | 'secondary' = r.Status === 'COMPLETED' ? 'success' : r.Status === 'ERROR' || r.Status === 'FAILED' ? 'danger' : r.Status === 'RUNNING' ? 'warning' : 'secondary'
              const isSelected = selectedRunId === r['Run ID'] || selectedIds.has(r['Run ID'])
              return (
                <div
                  key={r['Run ID']}
                  data-run-id={r['Run ID']}
                  role="listitem"
                  tabIndex={0}
                  aria-selected={isSelected}
                  aria-label={`Run ${r['Run ID']}, ${r.Model}, ${r.Benchmark}, ${r.Status}, ${r.Accuracy} — Enter to open`}
                  className={`group cursor-pointer outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--ring)] ${isSelected ? 'bg-primary/10' : 'hover:bg-muted/40'}`}
                  onClick={e => handleRowClick(e, r['Run ID'], safePage * PAGE_SIZE + i)}
                  onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); handleRowClick(e, r['Run ID'], safePage * PAGE_SIZE + i) } }}
                >
                  <div className="flex items-center gap-3 px-3 py-2.5">
                    <span onClick={e => e.stopPropagation()} onKeyDown={e => e.stopPropagation()} className="shrink-0">
                      <input type="checkbox" aria-label={`Select run ${r['Run ID']}`} checked={selectedIds.has(r['Run ID'])} onChange={() => toggleOne(r['Run ID'])} />
                    </span>
                    <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${statusDot}`} aria-hidden="true" />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="font-mono text-[11px] font-medium shrink-0 whitespace-nowrap">#{r['Run ID']}{(r['Retry Count'] ?? 0) > 0 ? <span className="text-muted-foreground" title={`Retried ${r['Retry Count']}x in place`}> ↻{r['Retry Count']}</span> : (r['Retry Of'] ? <span className="text-muted-foreground" title={`Retry of run ${r['Retry Of']}`}> ↻</span> : null)}</span>
                        {(r['Anti-loop Rejected'] ?? 0) > 0 && <span className="text-muted-foreground shrink-0" title="Anti-loop rejected samples. Tokens/time saved are upper bounds (assumes the model would have run to max_tokens).">↻ {r['Anti-loop Rejected']} loop{(r['Anti-loop Rejected'] ?? 0) === 1 ? '' : 's'} · {(r['Anti-loop Tokens Saved'] ?? 0) >= 1000 ? `${Math.round((r['Anti-loop Tokens Saved'] ?? 0) / 1000)}K` : (r['Anti-loop Tokens Saved'] ?? 0)} tok · {(r['Anti-loop Time Saved S'] ?? 0) >= 3600 ? `${((r['Anti-loop Time Saved S'] ?? 0) / 3600).toFixed(1)}h` : (r['Anti-loop Time Saved S'] ?? 0) >= 60 ? `${Math.round((r['Anti-loop Time Saved S'] ?? 0) / 60)}m` : `${r['Anti-loop Time Saved S'] ?? 0}s`} saved</span>}
                        <span className="truncate text-xs font-semibold" title={r.Model}>{r.Model}</span>
                        <CopyButton value={r.Model} className="shrink-0 opacity-70 hover:opacity-100" />
                        <span className="ml-auto shrink-0"><Badge variant={statusBadge} className="text-[10px]">{r.Status}</Badge></span>
                      </div>
                      <div className="flex items-center gap-2 mt-0.5 min-w-0 text-[11px] text-muted-foreground">
                        <span className="truncate font-medium text-foreground/80" title={r.Benchmark}>{r.Benchmark}</span>
                        {r.Benchmark === 'NIAHS' && r.Needles && r.Needles !== '—' ? <span className="shrink-0 font-mono">{r.Needles}</span> : <span className="shrink-0 whitespace-nowrap">{r['Avg Tokens'] ?? '—'} tok · med {r['Median Tokens'] ?? '—'}</span>}
                        {r.Batch && r.Batch !== '—' && <button className="shrink-0 hover:text-primary underline decoration-dotted underline-offset-2" title={`Load batch summary (${r.Batch})`} onClick={e => { e.stopPropagation(); loadBatch(String(r.Batch)) }}>batch</button>}
                      </div>
                      {r.Notes && r.Notes !== '—' ? (
                        <div className="text-[10px] text-muted-foreground truncate mt-0.5" title={r.Notes}>📝 {r.Notes}</div>
                      ) : null}
                    </div>
                    <div className="shrink-0 w-14 text-right">
                      <div className={`text-xs font-bold leading-none tabular-nums ${accuracyTone(r.Accuracy)}`}>{r.Accuracy}</div>
                    </div>
                    <div className="shrink-0 flex items-center gap-0.5" onClick={e => e.stopPropagation()} onKeyDown={e => e.stopPropagation()}>
                      <Button variant="outline" size="xs" aria-label={`Re-run ${r.Benchmark}`} title={`Re-run ${r.Benchmark}`} className="px-2" onClick={() => onRerun?.(r.Model, r.Benchmark, {})}>↻</Button>
                      {RESUMMABLE.includes(r.Status) && <Button variant="soft" size="xs" aria-label={`Resume run ${r['Run ID']}`} title={`Resume run ${r['Run ID']}`} className="px-2" onClick={() => handleResume(r['Run ID'])}>▶</Button>}
                      <Button variant="ghost" size="xs" aria-label={`Delete run #${r['Run ID']}`} title="Delete run" className="px-1.5 text-muted-foreground hover:text-red-600" onClick={() => setDeleteTarget(r['Run ID'])}>✕</Button>
                    </div>
                  </div>
                  {editingNotes === r['Run ID'] ? (
                    <div className="flex gap-1 px-3 pb-2" onClick={e => e.stopPropagation()} onKeyDown={e => e.stopPropagation()}>
                      <input className="flex-1 h-6 text-xs rounded border bg-card px-1.5" value={notesValue} onChange={e => setNotesValue(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') saveNotes(r['Run ID']); if (e.key === 'Escape') setEditingNotes(null) }} autoFocus placeholder="Notes…" />
                      <Button variant="ghost" size="xs" onClick={() => saveNotes(r['Run ID'])} loading={notesSaving} loadingText="">✓</Button>
                    </div>
                  ) : (
                    <div
                      className={`px-3 pb-1.5 -mt-0.5 transition-opacity ${r.Notes && r.Notes !== '—' ? '' : 'opacity-0 group-hover:opacity-100 focus-within:opacity-100 [@media(hover:none)]:opacity-100'}`}
                      onClick={e => e.stopPropagation()} onKeyDown={e => e.stopPropagation()}
                    >
                      <button className="text-[10px] text-muted-foreground hover:text-primary block text-left" onClick={() => { setEditingNotes(r['Run ID']); setNotesValue(!r.Notes || r.Notes === '—' ? '' : r.Notes) }}>＋ notes</button>
                    </div>
                  )}
                </div>
              )
            })}
            {!paginatedRuns.length && <div className="px-4 py-12 text-center text-sm text-muted-foreground">{historyFilter ? 'No runs match filter' : 'No runs yet — start one from the Run tab.'}</div>}
          </div>
        </CardContent>
      </Card>

      {filteredRuns.length > PAGE_SIZE && (
        <div className="flex items-center justify-center gap-3 text-sm">
          <Button variant="outline" size="sm" disabled={safePage===0} onClick={()=>setPage(p=>p-1)}>Previous</Button>
          <span className="text-xs text-muted-foreground font-mono">Page {safePage+1} / {totalPages}</span>
          <Button variant="outline" size="sm" disabled={safePage>=totalPages-1} onClick={()=>setPage(p=>p+1)}>Next</Button>
        </div>
      )}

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
            <CardHeader className="xl:sticky xl:top-0 z-20 rounded-t-xl border-b bg-card/95 backdrop-blur">
              <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
                Run #{selectedRunId}
                {runDetails.benchmark_name==='NIAHS' && runDetails.context_length && <Badge variant="outline" className="font-mono text-xs" title={typeof runDetails.context_length==='number' ? `${runDetails.context_length.toLocaleString()} tokens` : String(runDetails.context_length)}>{typeof runDetails.context_length==='number' ? `${Math.floor((runDetails.context_length as number)/1024)}K` : String(runDetails.context_length)}</Badge>}
                {runDetails.benchmark_name && <Badge variant="soft">{runDetails.benchmark_name}</Badge>}
                <Badge variant="outline" className="font-mono text-xs" title="Whether repetition/loop detection was disabled for this run. Use detection-off runs as clean dataset input.">Detection {runDetails.detection_off ? 'OFF' : 'ON'}</Badge>
                {!!runDetails.termination_reason && <Badge variant="outline" className="text-xs" title={runDetails.error_class ? `Error class: ${runDetails.error_class}` : undefined}>End: {runDetails.termination_reason}{runDetails.failed_at_index ? ` @${runDetails.failed_at_index}` : ''}</Badge>}
                {!!runDetails.run_meta?.dataset_sha256 && <Badge variant="outline" className="font-mono text-xs" title={`Dataset: ${runDetails.run_meta?.dataset_file || 'unknown'} (${runDetails.run_meta?.dataset_samples ?? '?'} samples)`}>dataset {String(runDetails.run_meta.dataset_sha256).slice(0, 8)}</Badge>}
                {api.normalizeQuantization(runDetails.run_meta?.model_quantization) && <Badge variant="outline" className="font-mono text-xs" title="Quantization captured when the run started">quant {api.normalizeQuantization(runDetails.run_meta?.model_quantization)}</Badge>}
                {!!runDetails.retry_of && <Badge variant="outline" className="text-xs" title={`This run re-ran only the failed samples of run ${runDetails.retry_of}`}>↻ Retry of run {runDetails.retry_of}</Badge>}
                {(runDetails.retry_count ?? 0) > 0 && <Badge variant="soft" className="font-mono text-xs" title="Accuracy after re-scoring this run's failed samples (in place or via a retry chain) — latest result per question wins">↻ {runDetails.retry_count} {runDetails.retry_count===1?'retry':'retries'} · effective accuracy {runDetails.effective_correct}/{runDetails.effective_total} ({runDetails.effective_accuracy}%)</Badge>}
                {(runDetails.anti_loop?.rejected ?? 0) > 0 && <Badge variant="soft" className="font-mono text-xs" title="Anti-loop rejected samples. Tokens/time saved are upper bounds (assumes the model would have run to max_tokens).">↻ {runDetails.anti_loop?.rejected} · {((runDetails.anti_loop?.tokens_saved ?? 0) >= 1000 ? `${Math.round((runDetails.anti_loop?.tokens_saved ?? 0) / 1000)}K` : (runDetails.anti_loop?.tokens_saved ?? 0))} tok · {((runDetails.anti_loop?.time_saved_s ?? 0) >= 3600 ? `${((runDetails.anti_loop?.time_saved_s ?? 0) / 3600).toFixed(1)}h` : (runDetails.anti_loop?.time_saved_s ?? 0) >= 60 ? `${Math.round((runDetails.anti_loop?.time_saved_s ?? 0) / 60)}m` : `${runDetails.anti_loop?.time_saved_s ?? 0}s`)} saved</Badge>}
                {canRetry && (
                  <span className="relative inline-flex items-stretch">
                    <Button
                      variant="outline" size="xs" className="rounded-r-none"
                      disabled={retryRuntimeGenerated}
                      loading={retryBusy}
                      loadingText="Retrying…"
                      title={retryRuntimeGenerated ? `${retryBenchName} generates its samples at runtime — failed samples cannot be retried; re-run instead` : `Re-run the ${failedCount} failed samples in place`}
                      onClick={() => selectedRunId !== null && handleRetryFailed(selectedRunId, failedCount)}
                    >
                      Retry failed ({failedCount})
                    </Button>
                    <Button
                      ref={retryTriggerRef}
                      variant="outline" size="xs" className="rounded-l-none border-l-0 px-1.5"
                      aria-label="Retry failed by failure type"
                      aria-haspopup="menu"
                      aria-expanded={retryMenuOpen}
                      disabled={retryRuntimeGenerated}
                      title={retryRuntimeGenerated ? `${retryBenchName} generates its samples at runtime — failed samples cannot be retried; re-run instead` : 'Retry only one failure class (repetition, skipped, …)'}
                      onClick={() => setRetryMenuOpen(v => !v)}
                      onKeyDown={e => { if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); setRetryMenuOpen(true) } }}
                    >
                      ▾
                    </Button>
                    {retryMenuOpen && (
                      <div
                        ref={retryMenuRef}
                        role="menu"
                        aria-label="Retry failure types"
                        onKeyDown={handleRetryMenuKeys}
                        className="absolute right-0 top-full z-30 mt-1 min-w-[13rem] rounded-lg border border-border bg-card p-1 text-xs shadow-lg"
                      >
                        <button
                          type="button" role="menuitem"
                          className="flex w-full items-center justify-between gap-3 rounded-md px-2 py-1.5 text-left hover:bg-muted/60 focus:bg-muted/60 focus:outline-none"
                          onClick={() => { if (selectedRunId !== null) handleRetryFailed(selectedRunId, failedCount); retryTriggerRef.current?.focus() }}
                        >
                          <span>All failed</span>
                          <span className="font-mono text-muted-foreground">{failureTotal}</span>
                        </button>
                        {RETRY_FAILURE_LABELS.map(({ key, label }) => {
                          const count = failureBreakdown?.[key] ?? 0
                          return (
                            <button
                              key={key} type="button" role="menuitem" disabled={count === 0}
                              className="flex w-full items-center justify-between gap-3 rounded-md px-2 py-1.5 text-left hover:bg-muted/60 focus:bg-muted/60 focus:outline-none disabled:cursor-not-allowed disabled:opacity-40"
                              onClick={() => { if (selectedRunId !== null) handleRetryFailed(selectedRunId, failedCount, key); retryTriggerRef.current?.focus() }}
                            >
                              <span>{label}</span>
                              <span className="font-mono text-muted-foreground">{count}</span>
                            </button>
                          )
                        })}
                        <div className="mt-1 border-t border-border pt-1">
                          <label className="flex items-center justify-between gap-2 px-2 py-1.5 text-muted-foreground">
                            <span title="Applies to the next retry from this menu — useful to give truncated no-answer samples more room">Max tokens</span>
                            <input
                              type="number" min={1} inputMode="numeric" placeholder="default"
                              aria-label="Max completion tokens for this retry"
                              value={retryMaxTokens}
                              onChange={e => setRetryMaxTokens(e.target.value)}
                              onKeyDown={e => e.stopPropagation()}
                              className="w-24 rounded-md border border-border bg-background px-2 py-1 text-right font-mono text-xs text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
                            />
                          </label>
                        </div>
                      </div>
                    )}
                  </span>
                )}
                <Button
                  variant="outline" size="xs" className="ml-auto"
                  aria-label="Rescore run"
                  disabled={!canRescore}
                  loading={rescoreBusy}
                  loadingText="Rescoring…"
                  title={canRescore ? 'Re-grade stored responses with current scorers — no model calls' : 'Rescore is available only for completed, failed or halted runs'}
                  onClick={handleRescoreClick}
                >
                  Rescore
                </Button>
                <Button variant="outline" size="xs" onClick={() => selectedRunId !== null && copyCard(selectedRunId)}>Copy trusted card</Button>
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="rounded-lg border bg-muted/30 p-3">
                {summaryPairs.title && <div className="text-sm font-semibold">{summaryPairs.title}</div>}
                {summaryPairs.pairs.length > 0 ? (
                  <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs leading-relaxed">
                    {summaryPairs.pairs.map(([k, v], i) => (
                      <Fragment key={i}>
                        <dt className="text-muted-foreground whitespace-nowrap">{k || '·'}</dt>
                        <dd className="font-medium break-words">{v}</dd>
                      </Fragment>
                    ))}
                  </dl>
                ) : !summaryPairs.title ? <span className="text-xs text-muted-foreground">No data</span> : null}
              </div>
              <div className="flex gap-2">
                <ExportFormatSelect value={exportFormat} onChange={setExportFormat} />
                <Button variant="outline" size="sm" loading={exportBusy} loadingText="Exporting…" onClick={() => {
                  if (selectedRunId === null) return
                  setExportBusy(true)
                  api.downloadAuthorized(
                    exportFormat === 'MD' ? `/export/runs/${selectedRunId}/markdown` : `/export/runs/${selectedRunId}?format=${exportFormat}`,
                    exportFormat === 'MD' ? `run_${selectedRunId}.md` : `run_${selectedRunId}.${exportFormat === 'XLSX' ? 'xlsx' : exportFormat.toLowerCase()}`,
                  ).catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
                    .finally(() => setExportBusy(false))
                }}>Export run</Button>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-semibold">Questions</span>
                <Badge variant="outline" className="font-mono">{runDetails.samples?.length || 0}</Badge>
                {(runDetails.samples_total ?? 0) > (runDetails.samples?.length || 0) && (
                  <Button
                    variant="link"
                    size="xs"
                    loading={detailsLoading}
                    loadingText="Loading samples…"
                    onClick={() => selectedRunId !== null && loadDetails(selectedRunId, true)}
                  >
                    Showing {runDetails.samples?.length || 0} of {runDetails.samples_total} — Load all samples
                  </Button>
                )}
                {sampleGroups.length > 1 && (
                  <select className="h-7 text-xs rounded-lg border bg-card px-2 ml-auto" value={sampleCategoryFilter} onChange={e=>setSampleCategoryFilter(e.target.value)}>
                    <option value="__all">All categories ({sampleGroups.length})</option>
                    {sampleGroups.map(g=><option key={g.name} value={g.name}>{g.name} — {g.correct}/{g.total} ({g.pct}%)</option>)}
                  </select>
                )}
              </div>
              <div className="overflow-auto rounded-lg border max-h-80">
                <table className="w-full text-sm">
                  <thead className="bg-muted/70 sticky top-0 text-xs">
                    <tr>
                      {([
                        { col: 'task', label: 'Task', align: 'left' },
                        { col: 'result', label: 'Result', align: 'left' },
                        { col: 'ttft', label: 'TTFT', align: 'right' },
                        { col: 'tps', label: 'TPS', align: 'right' },
                        { col: 'tokens', label: 'Tokens', align: 'right', title: 'Total tokens generated for this sample (thinking + response)' },
                        ...(sampleColumnFlags.elapsed ? [{ col: 'elapsed', label: 'Elapsed', align: 'right' }] : []),
                      ] as { col: NonNullable<typeof sampleSort>['col']; label: string; align: 'left' | 'right'; title?: string }[]).map(h => (
                        <th key={h.col} scope="col" aria-sort={sampleSort?.col === h.col ? (sampleSort.dir === 'asc' ? 'ascending' : 'descending') : 'none'} className={`p-2 font-semibold ${h.align === 'right' ? 'text-right' : 'text-left'}`} title={h.title}>
                          <button
                            type="button"
                            onClick={() => handleSampleSort(h.col)}
                            aria-pressed={sampleSort?.col === h.col}
                            title={`Sort by ${h.label}`}
                            className={`inline-flex items-center gap-1 hover:text-foreground ${sampleSort?.col === h.col ? 'text-foreground' : ''}`}
                          >
                            {h.label}{sampleSort?.col === h.col && <span className="text-primary">{sampleSort.dir === 'asc' ? '▲' : '▼'}</span>}
                          </button>
                        </th>
                      ))}
                      {sampleColumnFlags.error && <th scope="col" className="p-2 text-left font-semibold">Error</th>}
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {visibleSampleGroups.map(g=>(
                      <Fragment key={`cat-${g.name}`}>
                        <tr className="bg-muted/60">
                          <td colSpan={sampleColumnCount} className="px-2 py-1.5">
                            <div className="flex items-center gap-2">
                              <span className="text-[10px] font-semibold uppercase tracking-widest text-muted-foreground">{g.name}</span>
                              <span className="text-[11px] font-mono text-muted-foreground">{g.correct}/{g.total}</span>
                              <span className={`text-[11px] font-mono font-semibold ${accuracyTone(`${g.pct}%`)}`}>{g.pct}%</span>
                              <div className="ml-auto w-24 h-1 rounded-full bg-muted overflow-hidden"><div className={`h-full ${pctTone(g.pct)}`} style={{ width:`${g.pct}%` }} /></div>
                            </div>
                          </td>
                        </tr>
                        {g.rows.map((s,i)=>(
                          <tr key={`${g.name}-${i}`} className="hover:bg-muted/40">
                            <td className="p-2 font-mono text-xs">
                              <button
                                type="button"
                                aria-label={`Inspect sample ${api.sampleTask(s) || '—'}`}
                                title="Inspect stored sample metadata and scoring"
                                className="text-left hover:text-primary hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-[var(--ring)]"
                                onClick={() => handleInspect(s)}
                              >
                                {api.sampleTask(s) || '—'}
                              </button>
                            </td>
                            <td className="p-2">{s.Correct==='✅' ? '✅':'❌'}</td>
                            <td className="p-2 font-mono text-xs text-right tabular-nums">{api.sampleTtft(s)}</td>
                            <td className="p-2 font-mono text-xs text-right tabular-nums">{api.sampleTps(s)}</td>
                            <td className="p-2 font-mono text-xs text-right tabular-nums">{intMetric(sampleTokens(s))}</td>
                            {sampleColumnFlags.elapsed && <td className="p-2 font-mono text-xs text-right tabular-nums">{api.sampleElapsed(s)}</td>}
                            {sampleColumnFlags.error && <td className="p-2 text-xs text-muted-foreground max-w-[220px] truncate" title={api.sampleError(s)}>{api.sampleError(s) || '—'}</td>}
                          </tr>
                        ))}
                      </Fragment>
                    ))}
                    {!visibleSampleGroups.length && <tr><td colSpan={sampleColumnCount} className="p-4 text-center text-xs text-muted-foreground">No questions in this category</td></tr>}
                  </tbody>
                </table>
              </div>

              {runDetails.samples?.length>0 && (
                <div className="flex gap-2 items-end">
                  <div className="flex-1">
                    <label htmlFor="diff-task-select" className="text-xs text-muted-foreground mb-1 block">Task for diff & conversation</label>
                    <select id="diff-task-select" aria-label="Task for diff & conversation" className="w-full h-8 rounded-lg border bg-card px-2 text-xs" value={selectedTask} onChange={e=>setSelectedTask(e.target.value)}>
                      {runDetails.samples.map((s, i)=>{ const tid=api.sampleTask(s); const mark=s.Correct==='✅'?'✅':'❌'; return <option key={`${i}-${tid}`} value={tid}>{mark} {tid || '— (no task id)'}</option>})}
                    </select>
                  </div>
                  <Button size="sm" onClick={handleDiff} disabled={!selectedTask} loading={diffBusy} loadingText="Generating…" title={!selectedTask ? 'Select a task with a task ID first' : 'Generate diff'}>Generate diff</Button>
                </div>
              )}

              {diffHtml && (
                <div className="rounded-lg border overflow-hidden">
                  <div className="flex items-center justify-between px-3 py-2 bg-muted/50 border-b"><span className="text-xs font-semibold">Diff</span><button onClick={()=>{ setDiffHtml(''); setDiffAttempted(false) }} className="text-xs text-muted-foreground hover:text-foreground px-2 py-1 rounded hover:bg-muted">Close</button></div>
                  <div className="p-3 overflow-auto max-h-[520px] text-xs" dangerouslySetInnerHTML={{ __html: DOMPurify.sanitize(diffHtml) }} />
                </div>
              )}
              {diffAttempted && !diffHtml && (
                <div role="status" className="rounded-lg border border-dashed px-3 py-2 text-xs text-muted-foreground">
                  No diff available for “{selectedTask || '—'}”.
                </div>
              )}

              {conversation?.parseError && (
                <div role="alert" className="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-950/30 px-3 py-2 text-xs text-amber-800 dark:text-amber-300">
                  Conversation data for “{selectedTask}” could not be read — showing no turns.
                </div>
              )}
              {conversation && conversation.turns.length > 0 && (
                <div className="space-y-3">
                  <Button variant="outline" size="sm" onClick={()=>setShowConversation(v=>!v)}>{showConversation ? 'Hide conversation' : `View conversation (${conversation.turns.length} msgs · ${conversation.assistantTurns.length} turns)`}</Button>
                  {showConversation && <Card><CardHeader><CardTitle className="text-sm">Conversation — {selectedTask}</CardTitle></CardHeader><CardContent><ConversationViewer turns={conversation.turns} /></CardContent></Card>}
                  <TurnCharts turns={conversation.turns} />
                </div>
              )}

              {selectedRunId !== null && <RunTelemetryCharts runId={selectedRunId} />}

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {runDetails.token_chart?.length>0 ? (
                  <Card><CardHeader className="pb-2"><CardTitle className="text-sm flex flex-wrap items-center gap-2">Token distribution <Badge variant="outline" className="font-mono text-[11px]">avg {tokenStats.avgTotal.toFixed(1)}</Badge><span className="text-[11px] text-muted-foreground font-normal">think {tokenStats.avgThink.toFixed(0)} · resp {tokenStats.avgResp.toFixed(0)}</span></CardTitle></CardHeader>
                    <CardContent className="h-64" role="img" aria-label="Token distribution per sample, Thinking and Response stacked"><ResponsiveContainer width="100%" height="100%"><BarChart data={runDetails.token_chart} margin={{ bottom:40 }}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Sample" hide /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Thinking" fill="var(--chart-thinking)" stackId="a" /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Response" fill="var(--chart-response)" stackId="a" /><ReferenceLine y={tokenStats.avgTotal} stroke="var(--chart-accuracy)" strokeDasharray="4 4" /></BarChart></ResponsiveContainer></CardContent>
                  </Card>
                ) : <Card><CardHeader><CardTitle className="text-sm">Token distribution</CardTitle></CardHeader><CardContent className="h-64"><ChartEmpty message="No samples yet" className="h-full" /></CardContent></Card>}

                {runDetails.ttft_histogram?.length>0 ? (
                  <Card><CardHeader className="pb-2"><CardTitle className="text-sm flex items-center gap-2">TTFT histogram <Badge variant="outline" className="font-mono text-[11px]">avg {ttftAvg.toFixed(3)}s</Badge></CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Time to first token histogram"><ResponsiveContainer width="100%" height="100%"><BarChart data={runDetails.ttft_histogram}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="TTFT Range (s)" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Count" fill="var(--chart-ttft)" /></BarChart></ResponsiveContainer></CardContent></Card>
                ) : <Card><CardHeader><CardTitle className="text-sm">TTFT histogram</CardTitle></CardHeader><CardContent className="h-64"><ChartEmpty message="No samples yet" className="h-full" /></CardContent></Card>}

                {runDetails.tps_histogram?.length>0 ? (
                  <Card><CardHeader className="pb-2"><CardTitle className="text-sm flex items-center gap-2">TPS histogram <Badge variant="outline" className="font-mono text-[11px]">avg {tpsAvg.toFixed(1)} tok/s</Badge></CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Tokens per second histogram"><ResponsiveContainer width="100%" height="100%"><BarChart data={runDetails.tps_histogram}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="TPS Range" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Count" fill="var(--chart-tps)" /></BarChart></ResponsiveContainer></CardContent></Card>
                ) : <Card><CardHeader><CardTitle className="text-sm">TPS histogram</CardTitle></CardHeader><CardContent className="h-64"><ChartEmpty message="No samples yet" className="h-full" /></CardContent></Card>}

                {runDetails.category_chart?.length>0 ? (
                  <Card><CardHeader><CardTitle className="text-sm">Category scores</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Accuracy by category"><ResponsiveContainer width="100%" height="100%"><BarChart data={runDetails.category_chart}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Category" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Accuracy" fill="var(--chart-category)" /></BarChart></ResponsiveContainer></CardContent></Card>
                ) : <Card><CardHeader><CardTitle className="text-sm">Category scores</CardTitle></CardHeader><CardContent className="h-64"><ChartEmpty message="Single-category benchmark" className="h-full" /></CardContent></Card>}

                {depthData.length>0 && (
                  <Card><CardHeader><CardTitle className="text-sm">NIAHS — success by depth</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="NIAHS success rate by haystack depth"><ResponsiveContainer width="100%" height="100%"><BarChart data={depthData}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Depth" stroke="var(--chart-axis)" /><YAxis stroke="var(--chart-axis)" domain={[0,100]} /><Tooltip formatter={(v)=>`${v}%`} /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Accuracy">{depthData.map((d,i)=><Cell key={i} fill={d.Accuracy>=80?'var(--success)':d.Accuracy>=50?'var(--warning)':'var(--danger)'} />)}</Bar></BarChart></ResponsiveContainer></CardContent></Card>
                )}
              </div>
            </CardContent>
          </Card>
        </div>
      )}

      <Card>
        <CardHeader id="batch-summary"><CardTitle className="text-sm">Batch summary</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <div className="flex gap-2">
            <Input placeholder="Batch ID (or click “batch” on a run above)" value={batchId} onChange={e=>setBatchId(e.target.value)} className="h-8 text-xs" />
            <Button size="sm" onClick={()=>loadBatch()}>Load</Button>
          </div>
          {batchSummaryData && (
            <div className="overflow-auto rounded-lg border max-h-[320px]">
              <table className="w-full text-xs">
                <thead className="bg-muted sticky top-0"><tr>{Array.isArray(batchSummaryData.summary) && batchSummaryData.summary.length>0 && Object.keys(batchSummaryData.summary[0] as Record<string,unknown>).map(k=><th key={k} className="p-2 text-left font-semibold">{k}</th>)}</tr></thead>
                <tbody className="divide-y">{Array.isArray(batchSummaryData.summary) && batchSummaryData.summary.map((r:unknown,i:number)=>{ const row=r as Record<string,unknown>; return <tr key={i} className="hover:bg-muted/40">{Object.values(row).map((v:unknown,j:number)=><td key={j} className="p-2 font-mono">{String(v ?? '—')}</td>)}</tr>})}</tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle className="text-sm">Cross-run comparison</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <div className="flex gap-2">
            <Input placeholder="Run IDs, e.g. 1,2,3" value={compareIds} onChange={e=>setCompareIds(e.target.value)} className="h-8 text-xs" />
            <Button size="sm" onClick={handleCompare}>Compare</Button>
            {compareIds.trim() && <Button variant="outline" size="sm" title={exportFormat === 'MD' ? 'Comparison export supports CSV/JSON/Excel only — exporting CSV' : undefined} onClick={() =>
              api.downloadAuthorized(
                `/export/comparison?run_ids=${encodeURIComponent(compareIds)}&format=${exportFormat === 'MD' ? 'CSV' : exportFormat}`,
                `comparison.${exportFormat === 'XLSX' ? 'xlsx' : exportFormat === 'MD' ? 'csv' : exportFormat.toLowerCase()}`,
              ).catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
            }>Export</Button>}
          </div>
          {comparison && comparisonData && (
              <div className="space-y-4">
                {comparisonData.length>0 && (
                  <div className="overflow-auto rounded-lg border max-h-[320px]">
                    <table className="w-full text-xs whitespace-nowrap">
                      <thead className="bg-muted sticky top-0"><tr>{([
                        { h: 'Run', a: 'left' }, { h: 'Model', a: 'left' }, { h: 'Benchmark', a: 'left' }, { h: 'Status', a: 'left' },
                        { h: 'Acc %', a: 'right' }, { h: 'Corr/Total', a: 'right' }, { h: 'Avg TPS', a: 'right' }, { h: 'TTFT (s)', a: 'right' },
                        { h: 'Prompt TPS', a: 'right' }, { h: 'Thinking', a: 'right' }, { h: 'Response', a: 'right' }, { h: 'Total Tokens', a: 'right' },
                        { h: 'Avg Tok/Sample', a: 'right' }, { h: 'Med Tok/Sample', a: 'right' }, { h: 'Skipped', a: 'right' },
                      ] as { h: string; a: 'left' | 'right' }[]).map(({ h, a }) => <th key={h} className={`p-2 font-semibold ${a === 'right' ? 'text-right' : 'text-left'}`}>{h}</th>)}</tr></thead>
                      <tbody className="divide-y">{comparisonData.map((r, i) => (
                        <tr key={r['Run ID'] ?? i} className="hover:bg-muted/40">
                          <td className="p-2 font-mono">#{r['Run ID'] ?? '—'}</td>
                          <td className="p-2 max-w-[150px] truncate" title={r.Model}>{r.Model}</td>
                          <td className="p-2 max-w-[150px] truncate" title={r.Benchmark}>{r.Benchmark}</td>
                          <td className="p-2">{r.Status ?? '—'}</td>
                          <td className={`p-2 font-semibold text-right tabular-nums ${accuracyTone(`${fmtMetric(r.Accuracy, 2)}%`)}`}>{fmtMetric(r.Accuracy, 2) === '—' ? '—' : `${fmtMetric(r.Accuracy, 2)}%`}</td>
                          <td className="p-2 font-mono text-right tabular-nums">{r.Correct ?? '—'} / {r.Total ?? '—'}</td>
                          <td className="p-2 font-mono text-right tabular-nums">{fmtMetric(r['Avg TPS'])}</td>
                          <td className="p-2 font-mono text-right tabular-nums">{fmtMetric(r['Avg TTFT (s)'], 3)}</td>
                          <td className="p-2 font-mono text-right tabular-nums">{fmtMetric(r['Avg Prompt TPS (t/s)'])}</td>
                          <td className="p-2 font-mono text-right tabular-nums">{intMetric(r.Thinking)}</td>
                          <td className="p-2 font-mono text-right tabular-nums">{intMetric(r.Response)}</td>
                          <td className="p-2 font-mono text-right tabular-nums">{intMetric(r['Total Tokens'])}</td>
                          <td className="p-2 font-mono text-right tabular-nums">{fmtMetric(r['Avg Tokens/Sample'])}</td>
                          <td className="p-2 font-mono text-right tabular-nums">{fmtMetric(r['Median Tokens/Sample'])}</td>
                          <td className="p-2 font-mono text-right tabular-nums">{r.Skipped ?? 0}</td>
                        </tr>
                      ))}</tbody>
                    </table>
                  </div>
                )}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {comparison.accuracy?.length>0 && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Accuracy</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Accuracy per run in comparison"><ResponsiveContainer width="100%" height="100%"><BarChart data={comparison.accuracy}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Run" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} domain={[0,100]} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Accuracy" name="Accuracy %" fill="var(--chart-accuracy)" /></BarChart></ResponsiveContainer></CardContent></Card>}
                  {comparison.tokens?.length>0 && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Tokens / sample</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Average and median tokens per sample per run"><ResponsiveContainer width="100%" height="100%"><BarChart data={comparison.tokens}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Run" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Legend /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Avg Tokens/Sample" name="Avg" fill="var(--chart-tokens)" /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Median Tokens/Sample" name="Median" fill="var(--chart-thinking)" /></BarChart></ResponsiveContainer></CardContent></Card>}
                  {comparison.latency?.length>0 && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Speed (avg TPS)</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Average tokens per second per run"><ResponsiveContainer width="100%" height="100%"><BarChart data={comparison.latency}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Run" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Avg TPS" fill="var(--chart-latency-tps)" /></BarChart></ResponsiveContainer></CardContent></Card>}
                  {comparison.latency?.length>0 && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Time to first token</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Average time to first token per run"><ResponsiveContainer width="100%" height="100%"><BarChart data={comparison.latency}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Run" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Avg TTFT (s)" name="Avg TTFT (s)" fill="var(--chart-latency-ttft)" /></BarChart></ResponsiveContainer></CardContent></Card>}
                </div>
              </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle className="text-sm">Danger zone</CardTitle></CardHeader>
        <CardContent className="flex gap-2">
          <Input placeholder='Type "CONFIRM" to clear all history' value={clearConfirm} onChange={e=>setClearConfirm(e.target.value)} className="h-8 text-xs" />
          <Button variant="destructive" size="sm" onClick={handleClear} disabled={clearConfirm!=='CONFIRM'}>Clear all</Button>
        </CardContent>
      </Card>
      </aside>
      </div>{/* ── end master–detail grid ── */}

      <ConfirmDialog open={deleteTarget!==null} onOpenChange={o=>{ if(!o) setDeleteTarget(null)}} onConfirm={()=>{ if(deleteTarget!==null) handleDeleteRun(deleteTarget)}} title="Delete run" description={`Delete run #${deleteTarget}? It will be removed after an 8-second grace period — you can undo from the banner.`} confirmText="Delete" />
      <ConfirmDialog open={deleteTargets!==null} onOpenChange={o=>{ if(!o) setDeleteTargets(null)}} onConfirm={()=>{ if(deleteTargets!==null) handleDeleteRuns(deleteTargets)}} title={`Delete ${deleteTargets?.length || 0} runs`} description={`Delete runs ${deleteTargets?.join(', ')}? They will be removed after an 8-second grace period — you can undo from the banner.`} confirmText="Delete" />

      {/* Confirmation dialog with an inline dry-run choice. ConfirmDialog's
          description is string-only, so this uses the same Radix primitives
          and styling to keep the checkbox inside the (focus-trapped) dialog
          instead of aria-hidden behind it. */}
      <DialogPrimitive.Root open={rescoreOpen} onOpenChange={o => { if (!o) setRescoreOpen(false) }}>
        <DialogPrimitive.Portal>
          <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm" />
          <DialogPrimitive.Content className="fixed inset-0 z-50 flex items-center justify-center">
            <div className="w-full max-w-md mx-4 rounded-xl border border-primary/20 bg-card/95 p-6 shadow-2xl backdrop-blur-md animate-fadeInUp">
              <DialogPrimitive.Title className="text-lg font-bold text-foreground">Rescore stored responses</DialogPrimitive.Title>
              <DialogPrimitive.Description className="mt-2 text-sm text-muted-foreground">
                Re-grade stored responses with current scorers, no model calls.{' '}
                {rescorePreview?.result_count ?? 0} stored responses · mode {rescorePreview?.mode ?? '—'}.{' '}
                {rescoreDryRun
                  ? 'Dry run: nothing will be saved — review the counts before running for real.'
                  : 'This updates correctness and scoring details in place.'}
              </DialogPrimitive.Description>
              <label className="mt-4 flex items-center gap-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  aria-label="Dry run first"
                  checked={rescoreDryRun}
                  onChange={e => setRescoreDryRun(e.target.checked)}
                />
                Dry run first
              </label>
              <div className="mt-6 flex justify-end gap-3">
                <DialogPrimitive.Close asChild><Button variant="outline" size="sm">Cancel</Button></DialogPrimitive.Close>
                <Button variant="destructive" size="sm" onClick={confirmRescore} loading={rescoreBusy} loadingText={rescoreDryRun ? 'Running dry run…' : 'Rescoring…'}>
                  {rescoreDryRun ? 'Dry run' : 'Rescore'}
                </Button>
              </div>
            </div>
          </DialogPrimitive.Content>
        </DialogPrimitive.Portal>
      </DialogPrimitive.Root>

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
        <div role="alert" aria-live="assertive" className="fixed bottom-4 left-4 z-50 w-[320px] rounded-xl border border-amber-400/60 dark:border-amber-700 bg-card shadow-xl text-xs p-3 flex flex-col gap-2">
          <div className="flex items-start gap-2">
            <span aria-hidden className="mt-0.5 text-sm leading-none text-amber-500">⚠</span>
            <div className="min-w-0">
              <div className="font-semibold text-amber-700 dark:text-amber-400">
                {pendingDelete.kind === 'clear'
                  ? 'All history pending deletion'
                  : `${pendingDelete.ids.length} ${pendingDelete.ids.length === 1 ? 'run' : 'runs'} pending deletion`}
              </div>
              <div className="mt-0.5 text-muted-foreground">Server deletion in {pendingSeconds}s — undo to keep {pendingDelete.kind === 'clear' ? 'everything' : 'them'}.</div>
            </div>
          </div>
          <div className="flex items-center justify-end gap-2">
            <Button variant="outline" size="xs" onClick={undoPendingDelete}>Undo</Button>
            <Button variant="destructive" size="xs" onClick={flushPendingDeleteNow}>Delete now ({pendingSeconds}s)</Button>
          </div>
        </div>
      )}
    </div>
  )
}
