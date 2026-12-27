import { useState, useEffect, useMemo, useRef, useCallback } from 'react'
import * as api from '@/lib/api'
import { useAppDispatch, useAppSelector } from '@/lib/context'
import { useToast } from '@/components/ui/toast-provider'
import { errMsg } from './format'
import { PAGE_SIZE } from './RunsList'

const DELETE_GRACE_MS = 8000

// Columns whose values are numbers (or numeric strings) and sort numerically.
const NUMERIC_SORT_COLUMNS = new Set([
  'Run ID', 'Avg TPS', 'Avg TTFT', 'Avg Prompt TPS', 'Avg Tokens',
  'Median Tokens', 'Total Tokens', 'Thinking Tokens', 'Response Tokens',
  'Retry Count', 'Retry Of', 'Context Length Raw',
])

interface PendingDelete {
  runs: api.HistoryEntry[] | null
  kind: 'single' | 'bulk' | 'clear'
  ids: number[]
  timer: ReturnType<typeof setTimeout>
  expiresAt: number
}

interface UseRunHistoryOptions {
  selectedRunId: number | null
  onOpenRun: (runId: number) => void
  onDetachRun: () => void
  onClearDetails: () => void
  setLoadError: (message: string | null) => void
}

/**
 * The history master list: fetch/refresh, filter, sort, pagination, row
 * selection, notes editing, resume-queue controls and the 8s undo-able delete.
 */
export function useRunHistory({ selectedRunId, onOpenRun, onDetachRun, onClearDetails, setLoadError }: UseRunHistoryOptions) {
  const dispatch = useAppDispatch()
  const activeTab = useAppSelector(s => s.activeTab)
  const historyRefreshKey = useAppSelector(s => s.historyRefreshKey)
  const { toast } = useToast()
  const [runs, setRuns] = useState<api.HistoryEntry[]>([])
  // Bounded first load (500); total lets the header offer "Load all" instead
  // of always aggregating every run on the server.
  const [historyTotal, setHistoryTotal] = useState(0)
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set())
  const anchorRef = useRef<number | null>(null)
  const [sortColumn, setSortColumn] = useState<string>('Run ID')
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc')
  const [historyFilter, setHistoryFilter] = useState('')
  const [page, setPage] = useState(0)
  const [editingNotes, setEditingNotes] = useState<number | null>(null)
  const [notesValue, setNotesValue] = useState('')
  const [notesSaving, setNotesSaving] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<number | null>(null)
  const [deleteTargets, setDeleteTargets] = useState<number[] | null>(null)
  const [clearConfirm, setClearConfirm] = useState('')
  const [resumeQueue, setResumeQueue] = useState<api.ResumeQueueEntry[]>([])
  const [hiddenIds, setHiddenIds] = useState<Set<number>>(new Set())
  const [pendingDelete, setPendingDelete] = useState<PendingDelete | null>(null)
  const [pendingSeconds, setPendingSeconds] = useState(0)
  const pendingRef = useRef<PendingDelete | null>(null)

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
      // Numbers only for real numeric columns: stripping every non-digit from
      // names sorted "mistral-7b" as 7. Accuracy is a "90%" string but its
      // digits are meaningful, so it parses too.
      if (NUMERIC_SORT_COLUMNS.has(sortColumn) || sortColumn === 'Accuracy') {
        const numA = sortColumn === 'Accuracy'
          ? parseFloat(String(va).replace(/[^0-9.-]/g, ''))
          : Number(va)
        const numB = sortColumn === 'Accuracy'
          ? parseFloat(String(vb).replace(/[^0-9.-]/g, ''))
          : Number(vb)
        if (!isNaN(numA) && !isNaN(numB)) return sortDir === 'asc' ? numA - numB : numB - numA
      }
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

  // Leaderboard "View" hands us a run id: clear any filter hiding it, page to
  // it, open it, and scroll once the row is actually rendered.
  const historyFocusRunId = useAppSelector(s => s.historyFocusRunId)
  const pendingScrollRef = useRef<number | null>(null)
  const focusLoadAllRef = useRef<number | null>(null)
  useEffect(() => {
    if (historyFocusRunId === null || activeTab !== 'history') return
    const idx = filteredRuns.findIndex(r => r['Run ID'] === historyFocusRunId)
    if (idx === -1) {
      if (historyFilter !== '') { setHistoryFilter(''); return }
      // Runs not loaded yet: wait for the load.
      if (runs.length === 0) return
      // Only the first 500 are loaded but more exist (e.g. a Leaderboard
      // entry older than the loaded page): fetch them all once, then retry.
      if (historyTotal > runs.length && focusLoadAllRef.current !== historyFocusRunId) {
        focusLoadAllRef.current = historyFocusRunId
        void loadRuns(0)
        return
      }
      // Loaded everything we have and it still isn't here: give up (and drop
      // any stale pending scroll so a later render doesn't jump unexpectedly).
      pendingScrollRef.current = null
      dispatch({ type: 'SET_HISTORY_FOCUS_RUN', payload: null })
      return
    }
    setPage(Math.floor(idx / PAGE_SIZE))
    onOpenRun(historyFocusRunId)
    pendingScrollRef.current = historyFocusRunId
    dispatch({ type: 'SET_HISTORY_FOCUS_RUN', payload: null })
  }, [historyFocusRunId, activeTab, filteredRuns, historyFilter, runs.length, historyTotal, onOpenRun, dispatch])

  useEffect(() => {
    const id = pendingScrollRef.current
    if (id === null) return
    const el = document.querySelector(`[data-run-id="${id}"]`)
    if (el) { el.scrollIntoView({ behavior: 'smooth', block: 'center' }); pendingScrollRef.current = null }
  }, [paginatedRuns])

  const stats = useMemo(() => {
    const total = filteredRuns.length
    const completed = filteredRuns.filter(r => r.Status === 'COMPLETED').length
    const totalTokens = filteredRuns.reduce((sum, r) => sum + (r['Total Tokens'] || 0), 0)
    const benchmarks = [...new Set(filteredRuns.map(r => r.Benchmark))]
    const models = [...new Set(filteredRuns.map(r => r.Model))]
    let bestAcc = 0, bestModel = '—', bestBench = '—', bestRunId: number | string = '—'
    // Track the first run with a valid accuracy even when it is 0%, so a
    // genuine 0% renders as "0%" instead of the empty-state "—".
    for (const r of filteredRuns) {
      const acc = parseFloat((r.Accuracy || '0%').replace(/[^0-9.-]/g, ''))
      if (!isNaN(acc) && (bestRunId === '—' || acc > bestAcc)) {
        bestAcc = acc; bestModel = r.Model; bestBench = r.Benchmark; bestRunId = r['Run ID']
      }
    }
    return { total_runs: total, completed_runs: completed, total_tokens_generated: totalTokens, benchmarks_run: benchmarks, models_tested: models, best_accuracy: { model: bestModel, benchmark: bestBench, accuracy: bestRunId === '—' ? '—' : bestAcc, run_id: bestRunId } }
  }, [filteredRuns])

  // Mount-load + reload on refreshKey bump + reload on switch-to-history,
  // via a single effect (the previous pair both fired on mount, double-fetching).
  const historyDidMountRef = useRef(false)
  useEffect(() => {
    const first = !historyDidMountRef.current
    historyDidMountRef.current = true
    if (first || activeTab === 'history') loadRuns()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab, historyRefreshKey])

  // Sequence guards: concurrent loads happen by design (focus load-all vs
  // tab/refresh load); without them a slow earlier response overwrites the
  // newer one and silently drops rows until the next refresh.
  const loadRunsSeqRef = useRef(0)
  async function loadRuns(limit: number = 500) {
    const seq = ++loadRunsSeqRef.current
    try {
      setLoadError(null)
      const data = await api.loadHistory(limit)
      if (seq !== loadRunsSeqRef.current) return
      setRuns(data.runs || [])
      setHistoryTotal(data.total ?? (data.runs || []).length)
    } catch { if (seq === loadRunsSeqRef.current) setLoadError('Failed to load history') }
  }

  const loadResumeQueueSeqRef = useRef(0)
  const loadResumeQueue = useCallback(async () => {
    const seq = ++loadResumeQueueSeqRef.current
    try {
      const d = await api.getResumeQueue()
      if (seq === loadResumeQueueSeqRef.current) setResumeQueue(d.queue || [])
    } catch { if (seq === loadResumeQueueSeqRef.current) setResumeQueue([]) }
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
        onClearDetails()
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
    if (selectedRunId !== null && uniqueIds.includes(selectedRunId)) onDetachRun()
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

  function handleSort(col: string) {
    if (sortColumn === col) setSortDir(d => d === 'asc' ? 'desc' : 'asc')
    else { setSortColumn(col); setSortDir('asc') }
  }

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
      onOpenRun(runId)
      return
    }
    if (e.shiftKey && anchorRef.current !== null) {
      const ids = filteredRuns.map(r => r['Run ID'])
      const a = ids.indexOf(anchorRef.current)
      const b = globalIndex
      if (a !== -1 && b !== -1) {
        const [lo, hi] = a < b ? [a, b] : [b, a]
        setSelectedIds(new Set(ids.slice(lo, hi + 1)))
        onOpenRun(runId)
        return
      }
    }
    setSelectedIds(new Set([runId]))
    anchorRef.current = runId
    onOpenRun(runId)
  }

  function toggleOne(runId: number) {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(runId)) next.delete(runId); else next.add(runId)
      return next
    })
    anchorRef.current = runId
  }

  function clearSelection() {
    setSelectedIds(new Set())
    anchorRef.current = null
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

  async function saveNotes(runId: number) {
    if (notesSaving) return
    setNotesSaving(true)
    try {
      const res = await api.updateRunNotes(runId, notesValue)
      const saved = typeof res?.notes === 'string' ? res.notes : notesValue
      const truncated = saved.length < notesValue.length
      setEditingNotes(null)
      setNotesValue(saved)
      setRuns(prev => prev.map(r => r['Run ID'] === runId ? { ...r, Notes: saved } : r))
      toast({
        title: 'Notes saved',
        description: truncated ? `Trimmed to ${saved.length} characters.` : undefined,
        variant: 'default',
      })
    } catch { toast({ title: 'Failed to save notes', variant: 'error' }) }
    finally { setNotesSaving(false) }
  }

  function beginEditNotes(runId: number) {
    const r = runs.find(x => x['Run ID'] === runId)
    setEditingNotes(runId)
    setNotesValue(!r?.Notes || r.Notes === '—' ? '' : r.Notes)
  }

  function handleDeleteRun(runId: number) {
    const snapshot = runs.find(r => r['Run ID'] === runId) || null
    stagePendingDelete('single', [runId], snapshot ? [snapshot] : null)
    setDeleteTarget(null)
  }

  function handleDeleteRuns(ids: number[]) {
    const gone = new Set(ids)
    const snapshot = runs.filter(r => gone.has(r['Run ID']))
    stagePendingDelete('bulk', ids, snapshot)
    setDeleteTargets(null)
  }

  function handleClear() {
    setLoadError(null)
    const snapshot = runs
    stagePendingDelete('clear', snapshot.map(r => r['Run ID']), snapshot)
    setClearConfirm('')
  }

  return {
    runs, historyTotal, visibleRuns, filteredRuns, paginatedRuns, totalPages, safePage, stats,
    loadRuns, historyFilter, setHistoryFilter,
    sortColumn, sortDir, handleSort,
    page, setPage,
    selectedIds, handleRowClick, toggleOne, toggleAllOnPage, clearSelection,
    copyText, copyCard, copySelectedCards,
    resumeQueue, handleResume, handleCancelQueued, handleMoveQueued,
    editingNotes, notesValue, setNotesValue, notesSaving, saveNotes, beginEditNotes, setEditingNotes,
    pendingDelete, pendingSeconds, undoPendingDelete, flushPendingDeleteNow,
    deleteTarget, setDeleteTarget, deleteTargets, setDeleteTargets,
    handleDeleteRun, handleDeleteRuns,
    clearConfirm, setClearConfirm, handleClear,
  }
}

export type RunHistoryController = ReturnType<typeof useRunHistory>
