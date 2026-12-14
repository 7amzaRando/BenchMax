import { useState, useEffect, useRef, useMemo, type ReactNode } from 'react'
import { useToast } from '@/components/ui/toast-provider'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Progress } from '@/components/ui/progress'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { AlertDialog, type DialogAction } from '@/components/ui/alert-dialog'
import * as api from '@/lib/api'
import { useAppDispatch, useAppSelector } from '@/lib/context'
import { Hint } from '@/components/ui/hint'
import ScheduleDialog from '@/components/ScheduleDialog'

type BenchMeta = { label: string; name: string; category: string; docker: boolean; docker_partial?: boolean; runtime_generated?: boolean; vision?: boolean; samples: number; short: string }
const CATEGORY_ORDER = ["All","Coding","Reasoning","Knowledge","Instruction","Tool-Use","Long-Context","Vision","Composite","Safety","Speed","Custom"]

// Per-benchmark row emitted by the server in poll()'s batch_progress.summary.
// Covers every run row in the batch, including not-yet-started ones.
type BatchSummaryRow = {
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

export default function RunBenchmarkTab() {
  const dispatch = useAppDispatch()
  const connection = useAppSelector(s => s.connection)
  const activeRunId = useAppSelector(s => s.activeRunId)
  const activeBatchId = useAppSelector(s => s.activeBatchId)
  const runStatus = useAppSelector(s => s.runStatus)
  const pendingRerun = useAppSelector(s => s.pendingRerun)
  const activeTab = useAppSelector(s => s.activeTab)
  const runDefaults = useAppSelector(s => s.settings.runDefaults)
  const historyRefreshKey = useAppSelector(s => s.historyRefreshKey)
  const { toast } = useToast()
  const queueNotifiedRef = useRef(false)
  // Which queue id produced the completion toast. A brand-new (non-terminal)
  // queue must be able to notify again; without this, the first completion
  // silences every queue started later in the same session.
  const notifiedQueueIdRef = useRef<string | null>(null)
  const [benchmarks, setBenchmarks] = useState<BenchMeta[]>([])
  const [selectedBenchmarks, setSelectedBenchmarks] = useState<string[]>([])
  // Run defaults come from Settings (initial values only — per-run edits stay local).
  const [quickTest, setQuickTest] = useState(() => runDefaults.quickTest)
  const [temperature, setTemperature] = useState(() => runDefaults.temperature)
  const [useCustomTemp, setUseCustomTemp] = useState(() => runDefaults.useCustomTemp)
  const [maxTokens, setMaxTokens] = useState(() => runDefaults.maxTokens)
  const [systemPrompt, setSystemPrompt] = useState(() => runDefaults.systemPrompt)
  const [runMsg, setRunMsg] = useState('')
  const [contextWindow, setContextWindow] = useState('N/A')
  const [modelQuant, setModelQuant] = useState('')
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [disableRepDetection, setDisableRepDetection] = useState(() => runDefaults.disableRepDetection)
  const [contextLength, setContextLength] = useState(() => runDefaults.contextLength)
  const [streamTimeout, setStreamTimeout] = useState(() => runDefaults.streamTimeout ?? 300)
  const [streamRetries, setStreamRetries] = useState(() => runDefaults.streamRetries ?? 1)
  const [benchSearch, setBenchSearch] = useState('')
  const [categoryFilter, setCategoryFilter] = useState('All')
  const [modelSearch, setModelSearch] = useState('')
  const [selectedModels, setSelectedModels] = useState<string[]>([])
  // One model + this off = plain run/batch against the already-loaded model.
  // Multiple models always use the load → run → unload queue; this opt-in lets
  // a single model use the same lifecycle explicitly.
  const [loadModels, setLoadModels] = useState(false)
  const [queueState, setQueueState] = useState<Record<string, unknown> | null>(null)
  const [liveOverride, setLiveOverride] = useState<api.DisplayStatus | null>(null)
  /** Run id + creation time + the payload seen at refresh time, so only a
   *  genuinely newer poll tick for that run supersedes a manual snapshot. */
  const liveOverrideMetaRef = useRef<{ runId: number; ts: number; seenStatus: api.PollResponse | null } | null>(null)
  const [starting, setStarting] = useState(false)
  const [controlBusy, setControlBusy] = useState<'pause' | 'resume' | 'halt' | 'queue-pause' | 'queue-resume' | 'queue-halt' | 'queue-skip' | null>(null)
  const [haltConfirmOpen, setHaltConfirmOpen] = useState(false)
  const [queueHaltConfirmOpen, setQueueHaltConfirmOpen] = useState(false)
  const [queueSkipConfirmOpen, setQueueSkipConfirmOpen] = useState(false)
  const [errorDialog, setErrorDialog] = useState<{ open: boolean; title: string; description: ReactNode; actions?: DialogAction[] }>({ open: false, title: '', description: '' })
  const [scheduleOpen, setScheduleOpen] = useState(false)
  const mountedRef = useRef(true)

  const openError = (title: string, description: ReactNode, actions?: DialogAction[]) => setErrorDialog({ open: true, title, description, actions })
  const closeError = () => setErrorDialog(d => ({ ...d, open: false }))

  useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false } }, [])
  useEffect(() => {
    if (pendingRerun) {
      setSelectedBenchmarks([pendingRerun.benchmark])
      setSelectedModels([pendingRerun.model])
      setLoadModels(false)
      // Reveal the rerun target: a stale category pill or search text could
      // otherwise leave the benchmark hidden in the list.
      setCategoryFilter('All')
      setBenchSearch('')
      dispatch({ type: 'SET_CONNECTION', payload: { selectedModel: pendingRerun.model } })
      dispatch({ type: 'SET_PENDING_RERUN', payload: null })
    }
  }, [pendingRerun, dispatch])
  useEffect(() => {
    if (!runStatus) return
    // A fresh poll payload supersedes the manual snapshot for the same run.
    // When polls stall there is no new payload, so the refresh stays useful.
    // Comparing the payload object captured at refresh time avoids clearing an
    // override because of an older response that was already in flight.
    const meta = liveOverrideMetaRef.current
    if (meta && runStatus !== meta.seenStatus && meta.ts <= Date.now()) {
      const payloadRunId = runStatus.active_run_override ?? runStatus.live_turn?.run_id ?? activeRunId ?? null
      if (payloadRunId == null || payloadRunId === meta.runId) {
        liveOverrideMetaRef.current = null
        setLiveOverride(null)
      }
    }
    // Terminal states clear the live override; previously this compared the whole
    // poll response against status strings (always false), so it never ran.
    const terminal = runStatus.run_progress?.status_md && ['COMPLETED', 'FAILED', 'HALTED'].some(s => runStatus.run_progress?.status_md?.includes(s))
    if (terminal) {
      liveOverrideMetaRef.current = null
      setLiveOverride(null)
    }
  }, [runStatus, activeRunId])

  async function handleRefresh() {
    if (!activeRunId) return
    try {
      const d = await api.getRunStatus(activeRunId)
      liveOverrideMetaRef.current = { runId: activeRunId, ts: Date.now(), seenStatus: runStatus }
      setLiveOverride({
        status: d.status,
        accuracy: d.accuracy_display || `${d.accuracy}%`, avg_tps: `${d.avg_tps} t/s`, avg_ttft: `${d.avg_ttft} s`,
        token_stats: (() => { const tk = (d.thinking_tokens || 0) + (d.response_tokens || 0); const tp = tk ? Math.round((d.thinking_tokens||0)/tk*100):0; const rp = tk ? 100 - tp : 0; return `🧠 ${tp}% · 💬 ${rp}% · Σ ${tk}` })(),
        progress: d.total_samples ? d.current_index / d.total_samples : 0,
      })
    } catch (e: any) {
      toast({ title: 'Status refresh failed', description: e?.message || 'Could not load the latest run status.', variant: 'error' })
    }
  }

  useEffect(() => {
    let mounted = true
    api.getBenchmarks().then(d => {
      const list = (d.benchmarks || []) as BenchMeta[]
      if (!mounted) return
      setBenchmarks(list)
      setSelectedBenchmarks(prev => {
        const valid = prev.filter(n => list.some(b => b.name === n))
        return valid.length ? valid : (list[0] ? [list[0].name] : [])
      })
    }).catch(()=>{})
    return () => { mounted = false }
  }, [])

  useEffect(() => {
    if (!connection.selectedModel && connection.models.length > 0) dispatch({ type: 'SET_CONNECTION', payload: { selectedModel: connection.models[0] } })
  }, [connection.models, connection.selectedModel, dispatch])

  // Keep the composer's model list in sync with connected models (and with an
  // explicit selection arriving from Connection/History). Invalid ids are
  // dropped rather than silently sent to a start endpoint.
  useEffect(() => {
    setSelectedModels(prev => {
      const valid = prev.filter(m => connection.models.includes(m))
      if (valid.length) return valid
      if (connection.selectedModel && connection.models.includes(connection.selectedModel)) return [connection.selectedModel]
      return connection.models[0] ? [connection.models[0]] : []
    })
  }, [connection.models, connection.selectedModel])

  useEffect(() => {
    const meta = connection.metadata?.[connection.selectedModel]
    const ctx = api.modelContextLength(meta)
    setContextWindow(ctx ? String(ctx) : 'N/A')
    setModelQuant(api.modelQuantization(meta) || '')
  }, [connection.selectedModel, connection.metadata])

  const localRunStatus: api.DisplayStatus | null = runStatus?.run_progress ? {
    status: runStatus.run_progress.status_md || '', accuracy: runStatus.run_progress.accuracy || '0%', avg_tps: runStatus.run_progress.avg_tps || '—', avg_ttft: runStatus.run_progress.avg_ttft || '—', token_stats: runStatus.run_progress.token_stats || '—', progress: runStatus.run_progress.progress || 0,
  } : null
  const activeBatchData = runStatus?.batch_progress?.batch_id ? {
    batch_id: runStatus.batch_progress.batch_id, completed: runStatus.batch_progress.completed, total: runStatus.batch_progress.total, current_benchmark: runStatus.batch_progress.current_benchmark, eta: runStatus.batch_progress.eta, progress: runStatus.batch_progress.progress,
  } : null

  // Batch history powers the clock ETA below. api.loadHistory() rows are
  // newest-first (Run.id DESC) and carry a pre-formatted Duration for
  // terminal runs; we take the most recent COMPLETED run per benchmark.
  const [historyRuns, setHistoryRuns] = useState<api.HistoryEntry[]>([])
  useEffect(() => {
    if (!activeBatchId) return
    let mounted = true
    const load = () => { api.loadHistory(100).then(d => { if (mounted) setHistoryRuns(d.runs || []) }).catch(() => {}) }
    load()
    const id = setInterval(load, 15000)
    return () => { mounted = false; clearInterval(id) }
  }, [activeBatchId, historyRefreshKey])

  // Per-benchmark rows for the running batch, sorted by Run ID (= creation
  // order = execution order).
  const batchSummary = useMemo<BatchSummaryRow[] | null>(() => {
    const raw = runStatus?.batch_progress?.summary as BatchSummaryRow[] | undefined
    if (!Array.isArray(raw)) return null
    return [...raw].sort((a, b) => (Number(a['Run ID']) || 0) - (Number(b['Run ID']) || 0))
  }, [runStatus])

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

  const moveBenchmark = (index: number, dir: -1 | 1) => {
    setSelectedBenchmarks(prev => {
      const j = index + dir
      if (j < 0 || j >= prev.length) return prev
      const next = [...prev]
      const tmp = next[index]; next[index] = next[j]; next[j] = tmp
      return next
    })
  }
  const moveModel = (index: number, dir: -1 | 1) => {
    setSelectedModels(prev => {
      const j = index + dir
      if (j < 0 || j >= prev.length) return prev
      const next = [...prev]
      const tmp = next[index]; next[index] = next[j]; next[j] = tmp
      return next
    })
  }
  const sortBenchmarksAZ = () => setSelectedBenchmarks(prev => [...prev].sort((a, b) => a.localeCompare(b)))
  const sortModelsAZ = () => setSelectedModels(prev => [...prev].sort((a, b) => a.localeCompare(b)))

  const toggleModel = (name: string, checked: boolean) => {
    const next = checked
      ? (selectedModels.includes(name) ? selectedModels : [...selectedModels, name])
      : selectedModels.filter(m => m !== name)
    setSelectedModels(next)
    if (next.length === 1 && next[0] !== connection.selectedModel) {
      dispatch({ type: 'SET_CONNECTION', payload: { selectedModel: next[0] } })
    }
  }
  const selectAllModels = () => {
    setSelectedModels([...connection.models])
    if (connection.models.length === 1) dispatch({ type: 'SET_CONNECTION', payload: { selectedModel: connection.models[0] } })
  }
  const clearModels = () => setSelectedModels([])

  // Queue polling is server-driven now: a queue started elsewhere (CLI/MCP)
  // must still be visible even if the composer currently holds one model.
  useEffect(() => {
    if (activeTab && activeTab !== 'run') return
    const id = setInterval(async () => {
      if (!mountedRef.current) return
      if (document.hidden) return  // don't burn cycles/LAN traffic on a hidden tab
      try {
        const data = await api.getActiveModelQueue()
        if (!mountedRef.current) return
        setQueueState(data as Record<string, unknown>)
        const terminal = data.status === 'completed' || data.status === 'failed' || data.status === 'halted'
        // Re-arm on a different queue id once it is actually running. If the
        // first observation is already terminal (we missed its active phase),
        // leave the flag alone so the one completion toast still fires.
        if (data.queue_id && data.queue_id !== notifiedQueueIdRef.current) {
          notifiedQueueIdRef.current = data.queue_id
          if (!terminal) queueNotifiedRef.current = false
        }
        if (terminal && !queueNotifiedRef.current) {
          queueNotifiedRef.current = true
          toast({ title: "Model queue finished", description: `Queue ${data.status}: ${data.current_model_index}/${data.total_models} models`, variant: data.status === 'completed' ? 'success' : 'warning' })
        }
      } catch { /* transient poll failure — keep polling */ }
    }, 3000)
    return () => clearInterval(id)
  }, [toast, activeTab])

  const categories = useMemo(() => {
    const cats = new Set(benchmarks.map(b => b.category))
    return CATEGORY_ORDER.filter(c => c === 'All' || cats.has(c))
  }, [benchmarks])

  const filteredBenches = useMemo(() => {
    let list = benchmarks
    if (categoryFilter !== 'All') list = list.filter(b => b.category === categoryFilter)
    if (benchSearch.trim()) {
      const q = benchSearch.toLowerCase()
      list = list.filter(b => b.name.toLowerCase().includes(q) || b.label.toLowerCase().includes(q) || b.short.toLowerCase().includes(q))
    }
    return list
  }, [benchmarks, benchSearch, categoryFilter])

  // Category pills and search filter the list only — they never change what
  // is selected. The ordered selection strip below is the single source of
  // truth for what will actually run.
  const [dockerReady, setDockerReady] = useState<boolean | null>(null)
  useEffect(() => { api.getDockerStatus().then(s => { if (mountedRef.current) setDockerReady(!!s.image_exists) }).catch(() => { if (mountedRef.current) setDockerReady(null) }) }, [])

  const needsDocker = useMemo(
    () => selectedBenchmarks.some(n => benchmarks.find(b => b.name === n)?.docker),
    [selectedBenchmarks, benchmarks],
  )

  const needsVision = useMemo(
    () => selectedBenchmarks.some(n => benchmarks.find(b => b.name === n)?.vision),
    [selectedBenchmarks, benchmarks],
  )

  const needsDockerPartial = useMemo(() => {
    if (needsDocker) return false
    return selectedBenchmarks.some(n => benchmarks.find(b => b.name === n)?.docker_partial)
  }, [needsDocker, selectedBenchmarks, benchmarks])

  // One composer, three execution shapes. The user never picks a "mode": the
  // selection decides which endpoint is called, and the preview below says so.
  const useQueue = selectedModels.length > 1 || loadModels
  const execKind: 'queue' | 'batch' | 'single' = useQueue ? 'queue' : selectedBenchmarks.length === 1 ? 'single' : 'batch'
  const runCount = selectedModels.length * selectedBenchmarks.length

  async function handleStart() {
    if (starting) return
    if (!selectedModels.length) { openError('No model selected', 'Connect and select at least one model first.'); return }
    if (!selectedBenchmarks.length) { openError('No benchmark selected', 'Select at least one benchmark.'); return }

    setStarting(true)
    try {
      try {
        const { ok, issues, warnings } = await api.checkRunReadiness({ benchmarks: selectedBenchmarks, quick_test: quickTest })
        if (warnings?.length) {
          toast({ title: 'Heads up', description: warnings.map(w => w.message).join(' '), variant: 'default' })
        }
        if (!ok) {
          const actions: DialogAction[] = []
          if (issues.some(i => i.action === 'install_dataset')) actions.push({ label: 'Install datasets', variant: 'soft', onClick: async () => { closeError(); try { await api.installAllDatasets(); toast({ title: 'Install started', description: 'Datasets installing in background.', variant: 'success' }) } catch (e:any){ toast({ title:'Install failed', description:e.message, variant:'error'}) } } })
          if (issues.some(i => i.action === 'download_runtime')) actions.push({ label: 'Build Docker image', variant: 'soft', onClick: async () => { closeError(); try { const r = await api.downloadRuntimes(); toast({ title:'Docker', description:r.status, variant:'success'}) } catch(e:any){ toast({ title:'Build failed', description:e.message, variant:'error'}) } } })
          openError('Cannot start', (<div className="space-y-2"><p className="text-sm">Resolve these first:</p><ul className="list-disc pl-5 space-y-1 text-sm">{issues.map((i,idx)=><li key={idx}>{i.message}</li>)}</ul></div>), actions.length? actions: undefined)
          return
        }
      } catch (e: any) {
        // Degraded check, not a silent pass — the start still proceeds with a
        // visible warning so a broken readiness endpoint can't hide missing data.
        toast({ title: 'Readiness check unavailable', description: e?.message || 'Starting without a preflight check.', variant: 'warning' })
      }
      const common = {
        api_url: connection.apiUrl, api_key: connection.apiKey,
        temperature: useCustomTemp ? temperature : undefined,
        max_tokens: maxTokens, system_prompt: systemPrompt, quick_test: quickTest,
        disable_repetition_detection: disableRepDetection,
        context_length: contextLength, stream_timeout: streamTimeout, stream_retries: streamRetries,
      }
      try {
        if (execKind === 'queue') {
          const r = await api.startModelQueue({ models: selectedModels, benchmarks: selectedBenchmarks, ...common })
          // A locally started queue is a fresh completion candidate even if the
          // previous queue ended terminal moments ago.
          queueNotifiedRef.current = false
          notifiedQueueIdRef.current = null
          dispatch({ type: 'SET_ACTIVE_RUN_ID', payload: null }); dispatch({ type: 'SET_ACTIVE_BATCH_ID', payload: null }); setRunMsg(r.message)
        } else if (execKind === 'batch') {
          const r = await api.startBatch({ model: selectedModels[0], benchmarks: selectedBenchmarks, ...common })
          if (r.run_id) dispatch({ type:'SET_ACTIVE_RUN_ID', payload:r.run_id}); if (r.batch_id) dispatch({ type:'SET_ACTIVE_BATCH_ID', payload:r.batch_id}); setRunMsg(r.message)
        } else {
          const r = await api.startRun({ model: selectedModels[0], benchmark: selectedBenchmarks[0], ...common })
          dispatch({ type:'SET_ACTIVE_RUN_ID', payload:r.run_id}); dispatch({ type:'SET_ACTIVE_BATCH_ID', payload:null}); setRunMsg(r.message)
        }
      } catch (e:any) { openError('Failed to start', e.message) }
    } finally {
      setStarting(false)
    }
  }

  async function handlePause(){ if(!activeRunId) return; setControlBusy('pause'); try{ const r=await api.pauseRun(activeRunId); setRunMsg(r.status)}catch{ setRunMsg('Pause failed')} finally{ setControlBusy(null) } }
  async function handleResume(){ if(!activeRunId) return; setControlBusy('resume'); try{ const r=await api.resumeRun(activeRunId,{ api_url:connection.apiUrl, api_key:connection.apiKey, temperature: useCustomTemp? temperature:undefined, max_tokens:maxTokens, system_prompt:systemPrompt, quick_test:quickTest, disable_repetition_detection:disableRepDetection, context_length:contextLength, stream_timeout:streamTimeout, stream_retries:streamRetries}); setRunMsg(r.status)}catch{ setRunMsg('Resume failed')} finally{ setControlBusy(null) } }
  async function handleHalt(){ if(!activeRunId) return; setControlBusy('halt'); try{ const r=await api.haltRun(activeRunId); setRunMsg(r.status)}catch{ setRunMsg('Halt failed')} finally{ setControlBusy(null) } }
  async function handleHaltModelQueue(){ setControlBusy('queue-halt'); try{ const r=await api.haltModelQueue(); setRunMsg(r.status)}catch{ setRunMsg('Halt queue failed')} finally{ setControlBusy(null) } }
  async function handleSkipModelQueue(){ setControlBusy('queue-skip'); try{ const r=await api.skipModelQueue(); setRunMsg(r.status)}catch{ setRunMsg('Skip failed')} finally{ setControlBusy(null) } }
  async function handleQueuePause(runId:number){ setControlBusy('queue-pause'); try{ const r=await api.pauseRun(runId); setRunMsg(r.status)}catch{ setRunMsg('Pause failed')} finally{ setControlBusy(null) } }
  async function handleQueueResume(runId:number){ setControlBusy('queue-resume'); try{ const r=await api.resumeRun(runId,{}); setRunMsg(r.status)}catch{ setRunMsg('Resume failed')} finally{ setControlBusy(null) } }

  const displayStatus = liveOverride || localRunStatus
  const selBenchMeta = benchmarks.find(b => b.name === selectedBenchmarks[0])
  const planLabel = !selectedModels.length || !selectedBenchmarks.length
    ? 'Select models and benchmarks to build a run plan'
    : execKind === 'queue'
    ? `Model queue — ${selectedModels.length} model${selectedModels.length === 1 ? '' : 's'} × ${selectedBenchmarks.length} benchmark${selectedBenchmarks.length === 1 ? '' : 's'} (${runCount} runs, loads/unloads each model)`
    : execKind === 'batch'
      ? `Batch — 1 model × ${selectedBenchmarks.length} benchmarks (${runCount} runs, sequential)`
      : `Single run — 1 model × 1 benchmark`

  return (
    <div className="max-w-[1680px] w-full">
      {/* header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-full text-xs font-semibold border ${connection.connected ? 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/30 dark:text-emerald-300 dark:border-emerald-900' : 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/30 dark:text-amber-300 dark:border-amber-900'}`}>
            <span className={`w-1.5 h-1.5 rounded-full ${connection.connected ? 'bg-emerald-500' : 'bg-amber-500'}`} />
            {connection.connected ? (connection.selectedModel ? connection.selectedModel.slice(0,28) : 'Connected') : 'Not connected'}
          </div>
          {needsDocker && (dockerReady ? <Badge variant="success">✓ Docker ready</Badge> : <Badge variant="warning">🐳 Docker required</Badge>)}
          {needsDockerPartial && <Badge variant="warning" title="Only some questions need Docker — the rest run without it">◐ Docker · partial</Badge>}
          {needsVision && <Badge variant="secondary" title="Requires a vision-capable model">👁 Vision</Badge>}
          {modelQuant && <Badge variant="outline" className="hidden sm:inline-flex text-xs font-mono" title="Quantization reported by the provider">{modelQuant}</Badge>}
          <span className="hidden sm:inline text-xs font-mono text-muted-foreground border px-2 py-1 rounded-full bg-card" title={modelQuant ? `${modelQuant} · context in use` : 'Context in use'}>ctx {contextWindow}</span>
        </div>
        <Badge variant="soft" className="text-[11px]">{planLabel}</Badge>
      </div>

      {/* workbench: picker on the left, live mission control on the right */}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_minmax(340px,420px)] gap-5 items-start mt-5">
      <div className="space-y-5 min-w-0">
      <Card>
        <CardHeader>
          <CardTitle className="text-[14px]">Run plan</CardTitle>
          <CardDescription>
            Pick one or more models and one or more benchmarks. Execution follows the selection:
            one of each runs directly, many benchmarks run as a batch, many models run as a
            load → run → unload queue.
            {selBenchMeta ? ` First benchmark: ${selBenchMeta.category} · ${selBenchMeta.samples.toLocaleString()} samples.` : null}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-5">
          <div className="grid grid-cols-1 lg:grid-cols-[360px_1fr] gap-5">
            {/* model */}
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <div className="text-[11px] font-semibold tracking-widest uppercase text-muted-foreground">Models</div>
                <span className="text-xs text-muted-foreground font-mono">{selectedModels.length} selected</span>
              </div>
              <div className="space-y-2">
                <Input placeholder="Filter models…" value={modelSearch} onChange={e=>setModelSearch(e.target.value)} className="h-8 text-xs" />
                <div className="max-h-[220px] overflow-auto rounded-lg border divide-y bg-card">
                  {(modelSearch ? connection.models.filter(m=>m.toLowerCase().includes(modelSearch.toLowerCase())) : connection.models).map(m=>{
                    const q = api.modelQuantization(connection.metadata?.[m])
                    return (
                      <label key={m} className={`flex items-center gap-2 px-3 py-2 text-xs cursor-pointer ${selectedModels.includes(m) ? 'bg-primary/10' : 'hover:bg-muted/50'}`}>
                        <input type="checkbox" checked={selectedModels.includes(m)} onChange={e=>toggleModel(m, e.target.checked)} className="rounded" />
                        <span className="truncate font-mono">{m}</span>
                        {q && <span className="ml-auto text-[10px] font-mono text-muted-foreground" title="Quantization">{q}</span>}
                      </label>
                    )
                  })}
                  {!connection.models.length && <div className="text-xs text-muted-foreground p-4 text-center">No models — connect first</div>}
                </div>
                <div className="flex gap-2">
                  <Button variant="outline" size="xs" className="flex-1" onClick={selectAllModels}>Select all</Button>
                  <Button variant="outline" size="xs" className="flex-1" onClick={clearModels}>Clear</Button>
                </div>
              </div>
              {selectedModels.length > 0 && (
                <div className="rounded-lg border border-dashed border-border bg-muted/30 px-2.5 py-2 space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="text-[10px] font-semibold uppercase tracking-widest text-muted-foreground">Order of execution <span className="normal-case font-medium">— click ↑↓ to change</span></div>
                    <button type="button" onClick={sortModelsAZ} className="text-[10px] font-semibold text-primary hover:underline whitespace-nowrap">Sort A–Z</button>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {selectedModels.map((name, i) => (
                      <span key={name} className="inline-flex items-center gap-1 rounded-full border bg-card pl-1.5 pr-1 py-0.5 text-[10px] font-semibold">
                        <span className="font-mono text-muted-foreground">{i + 1}.</span>
                        <span className="max-w-[190px] truncate" title={name}>{name}</span>
                        <button type="button" aria-label={`Move ${name} up`} disabled={i === 0} onClick={() => moveModel(i, -1)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↑</button>
                        <button type="button" aria-label={`Move ${name} down`} disabled={i === selectedModels.length - 1} onClick={() => moveModel(i, 1)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↓</button>
                        <button type="button" aria-label={`Remove ${name}`} onClick={() => toggleModel(name, false)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-red-600 hover:bg-muted">✕</button>
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </div>

            {/* benchmarks */}
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <div className="text-[11px] font-semibold tracking-widest uppercase text-muted-foreground">Benchmarks</div>
                <span className="text-xs text-muted-foreground font-mono">{selectedBenchmarks.length} selected</span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {categories.map(cat=>(
                  <button key={cat} onClick={()=>setCategoryFilter(cat)} className={`px-2.5 py-1 rounded-full text-[11px] font-semibold border ${categoryFilter===cat ? 'bg-primary text-white border-primary' : 'bg-card border-border text-muted-foreground hover:border-[var(--border-strong)] hover:text-foreground'}`}>{cat}</button>
                ))}
              </div>
              <Input placeholder="Search benchmarks…" value={benchSearch} onChange={e=>setBenchSearch(e.target.value)} className="h-8 text-xs" />
              {selectedBenchmarks.length > 0 && (
                <div className="rounded-lg border border-dashed border-border bg-muted/30 px-2.5 py-2 space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="text-[10px] font-semibold uppercase tracking-widest text-muted-foreground">Order of execution <span className="normal-case font-medium">— click ↑↓ to change</span></div>
                    <button type="button" onClick={sortBenchmarksAZ} className="text-[10px] font-semibold text-primary hover:underline whitespace-nowrap">Sort A–Z</button>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {selectedBenchmarks.map((name, i) => (
                      <span key={name} className="inline-flex items-center gap-1 rounded-full border bg-card pl-1.5 pr-1 py-0.5 text-[10px] font-semibold">
                        <span className="font-mono text-muted-foreground">{i + 1}.</span>
                        <span className="max-w-[190px] truncate" title={name}>{name}</span>
                        <button type="button" aria-label={`Move ${name} up`} disabled={i === 0} onClick={() => moveBenchmark(i, -1)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↑</button>
                        <button type="button" aria-label={`Move ${name} down`} disabled={i === selectedBenchmarks.length - 1} onClick={() => moveBenchmark(i, 1)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↓</button>
                        <button type="button" aria-label={`Remove ${name}`} onClick={() => setSelectedBenchmarks(p => p.filter(x => x !== name))} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-red-600 hover:bg-muted">✕</button>
                      </span>
                    ))}
                  </div>
                </div>
              )}
              {selBenchMeta && (
                <div className="flex flex-wrap items-center gap-2 text-xs px-3 py-2 rounded-lg border bg-muted/40">
                  <Badge variant="outline" className="text-[11px]">{selBenchMeta.category}</Badge>
                  <span className="font-mono">{selBenchMeta.samples.toLocaleString()} samples</span>
                  {selBenchMeta.docker && <Badge variant="warning" className="text-[11px]">Docker</Badge>}
                  {!selBenchMeta.docker && selBenchMeta.docker_partial && <Badge variant="warning" className="text-[11px]" title="Only some questions need Docker — the rest run without it">Docker · partial</Badge>}
                  {selBenchMeta.vision && <Badge variant="secondary" className="text-[11px]">Vision</Badge>}
                  <span className="ml-auto text-muted-foreground truncate hidden sm:inline">{selBenchMeta.short}</span>
                </div>
              )}
              <div className="max-h-[260px] overflow-auto rounded-lg border divide-y bg-card">
                {filteredBenches.map(b=>{
                  const checked = selectedBenchmarks.includes(b.name)
                  return (
                    <label key={b.name} className={`flex items-center gap-3 px-3 py-2 cursor-pointer ${checked? 'bg-primary/10' : 'hover:bg-muted/50'}`}>
                      <input type="checkbox" checked={checked} onChange={e=> e.target.checked ? setSelectedBenchmarks(p=>[...p,b.name]) : setSelectedBenchmarks(p=>p.filter(x=>x!==b.name))} className="rounded" />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <span className="text-xs font-semibold truncate">{b.name}</span>
                          <Badge variant="outline" className="text-[10px] hidden sm:inline-flex">{b.category}</Badge>
                          {b.docker && <span className="text-[11px]">🐳</span>}
                          {!b.docker && b.docker_partial && <span className="text-[11px]" title="Docker needed for some questions only">◐</span>}
                          {b.vision && <span className="text-[11px]" title="Requires a vision-capable model">👁</span>}
                        </div>
                        <div className="text-[11px] text-muted-foreground truncate">{b.short} · {b.samples.toLocaleString()}</div>
                      </div>
                    </label>
                  )
                })}
                {!filteredBenches.length && <div className="text-xs text-muted-foreground p-4 text-center">No benchmarks match.</div>}
              </div>
            </div>
          </div>

          {/* run-wide toggles (shared by all execution shapes) */}
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg border bg-muted/30 px-3 py-2">
            <label className="flex items-center gap-2 text-xs text-muted-foreground cursor-pointer">
              <input type="checkbox" checked={quickTest} onChange={e=>setQuickTest(e.target.checked)} className="rounded" />
              Quick test — 5 samples per benchmark
            </label>
            <label className="flex items-center gap-2 text-xs text-muted-foreground cursor-pointer" title="Load each selected model, run every benchmark, then unload it. Automatically used when more than one model is selected.">
              <input type="checkbox" checked={loadModels || selectedModels.length > 1} onChange={e=>setLoadModels(e.target.checked)} disabled={selectedModels.length > 1} className="rounded" />
              Load models before running <span className="text-[10px] opacity-70">(unload after)</span>
            </label>
          </div>

          {/* advanced */}
          <div className="border-t pt-4">
            <button onClick={()=>setShowAdvanced(!showAdvanced)} className="text-xs font-semibold text-primary hover:underline flex items-center gap-1.5">
              <span className="text-[10px]">{showAdvanced ? '▾' : '▸'}</span> {showAdvanced ? 'Hide' : 'Show'} advanced settings
            </button>
            {showAdvanced && (
              <div className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-5 p-4 rounded-xl border bg-muted/30">
                <div className="space-y-4">
                  <div className="space-y-2">
                    <label className="flex items-center gap-2 text-xs font-semibold">
                      <input type="checkbox" checked={useCustomTemp} onChange={e=>setUseCustomTemp(e.target.checked)} className="rounded" />
                      Custom temperature
                    </label>
                    {useCustomTemp ? (
                      <div className="pl-6 space-y-1">
                        <div className="flex justify-between text-xs text-muted-foreground"><span>Temperature</span><span className="font-mono">{temperature.toFixed(2)}</span></div>
                        <input type="range" min={0} max={1} step={0.05} value={temperature} onChange={e=>setTemperature(parseFloat(e.target.value))} className="w-full accent-[var(--primary)]" />
                        <div className="flex justify-between text-[11px] text-muted-foreground font-mono"><span>0.0</span><span>1.0</span></div>
                      </div>
                    ) : <p className="pl-6 text-xs text-muted-foreground">Uses model default (recommended).</p>}
                  </div>
                  <div className="space-y-1.5">
                    <div className="flex justify-between text-xs font-semibold"><span>Max tokens</span><span className="font-mono text-muted-foreground">{maxTokens.toLocaleString()}</span></div>
                    <input type="range" min={256} max={32768} step={256} value={maxTokens} onChange={e=>setMaxTokens(parseInt(e.target.value))} className="w-full accent-[var(--primary)]" />
                    <div className="flex justify-between text-[11px] text-muted-foreground font-mono"><span>256</span><span>32K</span></div>
                  </div>
                </div>
                <div className="space-y-4">
                  <div className="space-y-1.5">
                    <div className="flex justify-between text-xs font-semibold"><span>Context length (NIAHS / RULER)</span><span className="font-mono text-muted-foreground">{contextLength.toLocaleString()}</span></div>
                    <input type="range" min={1024} max={250000} step={1024} value={contextLength} onChange={e=>setContextLength(parseInt(e.target.value))} className="w-full accent-[var(--primary)]" />
                    <div className="flex justify-between text-[11px] text-muted-foreground font-mono"><span>1K</span><span>250K</span></div>
                  </div>
                  <label className="flex items-start gap-2 text-xs text-muted-foreground cursor-pointer">
                    <input type="checkbox" checked={disableRepDetection} onChange={e=>setDisableRepDetection(e.target.checked)} className="rounded mt-0.5" />
                    <span>Disable loop detection <span className="text-amber-600">(loops waste tokens)</span></span>
                  </label>
                  <div className="space-y-1.5">
                    <div className="flex justify-between text-xs font-semibold"><span>Stream timeout<Hint text="Max silence from the model before a sample is declared stalled. Long-context models need more." /></span><span className="font-mono text-muted-foreground">{streamTimeout}s</span></div>
                    <input type="range" min={30} max={3600} step={30} value={streamTimeout} onChange={e=>setStreamTimeout(parseInt(e.target.value))} className="w-full accent-[var(--primary)]" aria-label="Stream timeout seconds" />
                    <div className="flex justify-between text-[11px] text-muted-foreground font-mono"><span>30s</span><span>60m</span></div>
                  </div>
                  <div className="space-y-1.5">
                    <div className="flex justify-between text-xs font-semibold"><span>Stream retries</span><span className="font-mono text-muted-foreground">{streamRetries}</span></div>
                    <input type="range" min={0} max={5} step={1} value={streamRetries} onChange={e=>setStreamRetries(parseInt(e.target.value))} className="w-full accent-[var(--primary)]" aria-label="Stream retries" />
                    <div className="flex justify-between text-[11px] text-muted-foreground font-mono"><span>0</span><span>5</span></div>
                  </div>
                </div>
                <div className="md:col-span-2 space-y-1.5">
                  <label className="text-xs font-semibold">System prompt</label>
                  <textarea className="w-full h-20 rounded-lg border bg-card p-3 text-xs font-mono resize-none focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary/40" value={systemPrompt} onChange={e=>setSystemPrompt(e.target.value)} placeholder="System instructions…" />
                </div>
              </div>
            )}
          </div>

          {/* actions */}
          <div className="flex flex-wrap items-center gap-3 pt-1">
            <Button size="lg" onClick={handleStart} loading={starting} loadingText="Starting…" disabled={!connection.connected || !selectedModels.length || !selectedBenchmarks.length} className="min-w-[210px]">
              {execKind === 'queue' ? `Start queue (${selectedModels.length}×${selectedBenchmarks.length})` : execKind === 'batch' ? `Start batch (${selectedBenchmarks.length})` : 'Start benchmark'}
            </Button>
            <Button variant="outline" size="sm" onClick={() => setScheduleOpen(true)}
              disabled={!selectedModels.length || !selectedBenchmarks.length}
              title="Run this plan on a cron schedule">
              Schedule…
            </Button>
            {!connection.connected && <span className="text-xs text-amber-700 dark:text-amber-400">Connect a model first (⌘1) to enable Start.</span>}
            {connection.connected && (!selectedModels.length || !selectedBenchmarks.length) && <span className="text-xs text-muted-foreground">Select models + benchmarks</span>}
            {activeRunId && (
              <div className="flex gap-1.5">
                <Button variant="outline" size="sm" onClick={handlePause} loading={controlBusy === 'pause'} title="Pause this run" aria-label="Pause run">⏸</Button>
                <Button variant="outline" size="sm" onClick={handleResume} loading={controlBusy === 'resume'} title="Resume this run" aria-label="Resume run">▶</Button>
                <Button variant="destructive" size="sm" onClick={()=>setHaltConfirmOpen(true)} loading={controlBusy === 'halt'} aria-label="Halt run">⏹ Halt run</Button>
              </div>
            )}
            {queueState && !['completed','failed','idle','halted'].includes(queueState.status as string) && (
              <div className="flex gap-1.5">
                {!!queueState.run_id && (
                  <>
                    <Button variant="outline" size="sm" loading={controlBusy === 'queue-pause'} title="Pause current run (queue waits here)" aria-label="Pause current run" onClick={()=>handleQueuePause(queueState.run_id as number)}>⏸</Button>
                    <Button variant="outline" size="sm" loading={controlBusy === 'queue-resume'} title="Resume current run in this queue" aria-label="Resume current run" onClick={()=>handleQueueResume(queueState.run_id as number)}>▶</Button>
                  </>
                )}
                <Button variant="outline" size="sm" onClick={()=>setQueueSkipConfirmOpen(true)} loading={controlBusy === 'queue-skip'}>⏭ Skip</Button>
                <Button variant="destructive" size="sm" onClick={()=>setQueueHaltConfirmOpen(true)} loading={controlBusy === 'queue-halt'}>⏹ Halt queue</Button>
              </div>
            )}
            <span className="ml-auto text-xs text-muted-foreground max-w-[260px] truncate hidden sm:inline">{runMsg}</span>
          </div>

          <ConfirmDialog open={haltConfirmOpen} onOpenChange={setHaltConfirmOpen} onConfirm={()=>{ handleHalt(); setHaltConfirmOpen(false)}} title="Halt run?" description="Partial results are preserved. The run can be resumed later from where it stopped." />
          <ConfirmDialog open={queueHaltConfirmOpen} onOpenChange={setQueueHaltConfirmOpen} onConfirm={()=>{ handleHaltModelQueue(); setQueueHaltConfirmOpen(false)}} title="Halt model queue?" description="Current model will be unloaded and queue stopped." />
          <ConfirmDialog open={queueSkipConfirmOpen} onOpenChange={setQueueSkipConfirmOpen} onConfirm={()=>{ handleSkipModelQueue(); setQueueSkipConfirmOpen(false)}} title="Skip model?" confirmText="Skip" description="Skip current model and move to next." />
          <AlertDialog open={errorDialog.open} onOpenChange={o=>setErrorDialog(d=>({...d, open:o}))} title={errorDialog.title} description={errorDialog.description} actions={errorDialog.actions} />
          <ScheduleDialog
            open={scheduleOpen}
            onOpenChange={setScheduleOpen}
            models={selectedModels}
            benchmarks={selectedBenchmarks}
            params={{
              api_url: connection.apiUrl,
              temperature: useCustomTemp ? temperature : undefined,
              max_completion_tokens: maxTokens,
              system_prompt: systemPrompt,
              quick_test: quickTest,
              disable_repetition_detection: disableRepDetection,
              context_length: contextLength,
              stream_timeout: streamTimeout,
              stream_retries: streamRetries,
            }}
          />
        </CardContent>
      </Card>
      </div>

      {/* mission-control column: queue, run progress, batch ETA — sticky on wide screens */}
      <aside className="space-y-5 min-w-0 xl:sticky xl:top-[4.5rem]" aria-label="Run status">
      {queueState && ['running','pending','loading','paused','halted','completed','failed'].includes(queueState.status as string) && (
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-sm flex items-center gap-2">
              <span className={`w-2 h-2 rounded-full ${queueState.status==='running' ? 'bg-emerald-500 animate-pulse' : queueState.status==='completed' ? 'bg-emerald-600' : 'bg-red-500'}`} />
              Model queue — {(queueState.queue_id as string)?.slice(0,8) || '…'}
              <Badge variant={queueState.status==='running' ? 'warning' : queueState.status==='completed' ? 'success' : 'danger'} className="ml-1 capitalize">{queueState.status as string}</Badge>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <Progress value={(queueState.total_models as number)>0 ? (((queueState.current_model_index as number)+(queueState.status==='running'?1:0))/(queueState.total_models as number))*100 : 0} />
            <div className="grid grid-cols-2 gap-2">
              <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Models</div><div className="font-mono text-[12px] mt-1">{queueState.status==='running' ? (queueState.current_model_index as number)+1 : (queueState.current_model_index as number)}/{queueState.total_models as number}</div></div>
              <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Current model</div><div className="font-mono text-xs mt-1 truncate">{(queueState.models as string[])?.[queueState.current_model_index as number] || '—'}</div></div>
              <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Current benchmark</div><div className="font-mono text-xs mt-1 truncate">{(queueState.current_benchmark as string) || '—'}</div></div>
              <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Status</div><div className="font-mono text-xs mt-1 truncate">{(queueState.message as string) || '—'}</div></div>
            </div>
            {queueState.accuracy!==undefined && (
              <>
                {(queueState.total_samples as number)>0 && <Progress value={((queueState.sample_progress as number||0)/(queueState.total_samples as number))*100} className="h-1" />}
                <div className="grid grid-cols-2 gap-2">
                  {[
                    { label:'Throughput', value: queueState.avg_tps },
                    { label:'TTFT', value: queueState.avg_ttft },
                    { label:'Accuracy', value: queueState.accuracy },
                    { label:'Tokens', value: (queueState.token_stats as string) || '—' },
                  ].map(m=>(
                    <div key={m.label} className={`rounded-lg border bg-muted/40 px-3 py-2 ${m.label==='Tokens' ? 'col-span-2' : ''}`}><div className="text-[10px] tracking-widest uppercase text-muted-foreground">{m.label}</div><div className="font-mono text-[12px] mt-1 break-words">{String(m.value)}</div></div>
                  ))}
                </div>
              </>
            )}
          </CardContent>
        </Card>
      )}

      {displayStatus && (
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-sm flex items-center gap-2">
              <span className={`w-2 h-2 rounded-full ${displayStatus.status?.includes('RUNNING') ? 'bg-emerald-500 animate-pulse' : 'bg-zinc-400'}`} />
              Live progress
              <span className="text-xs font-normal text-muted-foreground truncate hidden sm:inline">{displayStatus.status}</span>
              <Button variant="outline" size="xs" className="ml-auto" onClick={handleRefresh}>↻ Refresh</Button>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <Progress value={(displayStatus.progress || 0)*100} />
            {runStatus?.live_turn && (
              <div className="flex items-center gap-3 px-3 py-2 rounded-lg bg-primary/10 border border-primary/20 text-xs">
                <span className="w-2 h-2 rounded-full bg-primary animate-pulse" />
                <span className="font-semibold">Turn {runStatus.live_turn.turn}/{runStatus.live_turn.max_turns}</span>
                <span className="text-muted-foreground">· {Math.round(runStatus.live_turn.elapsed)}s</span>
                <Progress value={(runStatus.live_turn.turn/runStatus.live_turn.max_turns)*100} className="flex-1 h-1.5 ml-2" />
              </div>
            )}
            {runStatus?.docker_wait && (
              <div className="flex items-center gap-3 px-3 py-2 rounded-lg bg-amber-500/10 border border-amber-500/30 text-xs">
                <span className="w-2 h-2 rounded-full bg-amber-500 animate-pulse" />
                <span className="font-semibold">Docker unavailable</span>
                <span className="text-muted-foreground">{runStatus.docker_wait.message}</span>
              </div>
            )}
            <div className="grid grid-cols-2 gap-2">
              {[
                { label:'Throughput', value: displayStatus.avg_tps },
                { label:'TTFT', value: displayStatus.avg_ttft },
                { label:'Accuracy', value: displayStatus.accuracy },
                { label:'Tokens', value: displayStatus.token_stats || '—' },
                { label:'ETA', value: runStatus?.run_progress?.eta || '—' },
              ].map(m=>(
                <div key={m.label} className={`rounded-lg border bg-muted/40 px-3 py-2 ${m.label==='Tokens' ? 'col-span-2' : ''}`}>
                  <div className="text-[10px] tracking-widest uppercase text-muted-foreground">{m.label}</div>
                  <div className="font-mono text-[12px] mt-1 break-words">{String(m.value)}</div>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      {activeBatchData && (
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-sm flex items-center gap-2">
              <span className="w-2 h-2 rounded-full bg-violet-500 animate-pulse" />
              Batch — {(activeBatchData.batch_id as string)?.slice(0,8)}
              <span className="text-xs font-normal text-muted-foreground">{activeBatchData.completed as number}/{activeBatchData.total as number} completed</span>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <Progress value={(activeBatchData.progress as number)*100} />
            <div className="grid grid-cols-3 gap-2">
              <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Current</div><div className="font-mono text-xs mt-1 truncate">{(activeBatchData.current_benchmark as string) || '—'}</div></div>
              <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Completed</div><div className="font-mono text-[12px] mt-1">{activeBatchData.completed as number}/{activeBatchData.total as number}</div></div>
              <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">ETA</div><div className="font-mono text-[12px] mt-1">{(activeBatchData.eta as string) || '—'}</div>{batchEta && <div className="text-[10px] text-muted-foreground mt-0.5 leading-tight" title="Estimated from your recent run history for these benchmarks; updates as runs finish">{batchEta.text}</div>}</div>
            </div>
            {batchSummary && batchSummary.length > 0 && (
              <div className="rounded-lg border divide-y overflow-hidden">
                {batchSummary.map(row => {
                  const bench = String(row.Benchmark)
                  const runId = Number(row['Run ID']) || 0
                  const status = String(row.Status || '').toUpperCase()
                  const isCurrent = bench === activeBatchData.current_benchmark
                  const isDoneRow = status === 'COMPLETED'
                  const isRunningRow = status === 'RUNNING'
                  const isFailedRow = status === 'FAILED' || status === 'HALTED'
                  const total = Number(row.Total ?? 0)
                  const acc = total > 0 && row.Accuracy != null ? String(row.Accuracy) : '—'
                  const tpsNum = typeof row['Avg TPS'] === 'number' ? row['Avg TPS'] : parseFloat(String(row['Avg TPS'] ?? ''))
                  const tpsText = Number.isFinite(tpsNum) && tpsNum > 0 ? `${Math.round(tpsNum)} t/s` : null
                  const statusText = isDoneRow ? 'done' : isRunningRow ? 'running…' : isFailedRow ? (status === 'FAILED' ? 'failed' : 'halted') : 'waiting'
                  const statusTone = isDoneRow ? 'text-emerald-600 dark:text-emerald-400' : isRunningRow ? 'text-amber-600 dark:text-amber-400' : isFailedRow ? 'text-red-500' : 'text-muted-foreground'
                  return (
                    <div key={`${runId}-${bench}`} className={`flex items-center gap-2.5 pl-2.5 pr-3 py-2 text-xs border-l-2 ${isCurrent ? 'bg-primary/5 border-l-primary' : 'border-l-transparent'}`}>
                      {isDoneRow
                        ? <svg className="w-3.5 h-3.5 text-emerald-500 shrink-0" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M3 8.5l3.5 3.5L13 4.5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/></svg>
                        : isRunningRow
                          ? <span className="w-2 h-2 rounded-full bg-amber-400 animate-pulse shrink-0" aria-hidden="true" />
                          : isFailedRow
                            ? <span className="w-2 h-2 rounded-full bg-red-500 shrink-0" aria-hidden="true" />
                            : <span className="w-2 h-2 rounded-full bg-zinc-400 shrink-0" aria-hidden="true" />}
                      <span className="font-semibold truncate">{bench}</span>
                      <span className="font-mono text-[10px] text-muted-foreground shrink-0">#{runId}</span>
                      <div className="ml-auto flex items-center gap-3 shrink-0">
                        {tpsText && <span className="font-mono text-[10px] text-muted-foreground">{tpsText}</span>}
                        <span className="font-mono text-[11px] w-14 text-right">{acc}</span>
                        <span className={`text-[10px] w-14 text-right ${statusTone}`}>{statusText}</span>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </CardContent>
        </Card>
      )}
      </aside>
      </div>
    </div>
  )
}
