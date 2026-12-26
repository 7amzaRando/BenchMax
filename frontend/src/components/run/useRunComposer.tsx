import { useState, useEffect, useRef, useMemo, type ReactNode } from 'react'
import * as api from '@/lib/api'
import { useAppDispatch, useAppSelector } from '@/lib/context'
import { errorMessage, shallowEqual } from '@/lib/utils'
import { useToast } from '@/components/ui/toast-provider'
import type { DialogAction } from '@/components/ui/alert-dialog'

export type BenchMeta = { label: string; name: string; category: string; docker: boolean; docker_partial?: boolean; runtime_generated?: boolean; vision?: boolean; samples: number; short: string }
export const CATEGORY_ORDER = ["All","Coding","Reasoning","Knowledge","Instruction","Tool-Use","Long-Context","Vision","Composite","Safety","Speed","Custom"]
export type ControlBusy = 'pause' | 'resume' | 'halt' | 'queue-pause' | 'queue-resume' | 'queue-halt' | 'queue-skip' | null

interface UseRunComposerOptions {
  setRunMsg: (message: string) => void
  controlBusy: ControlBusy
  setControlBusy: (busy: ControlBusy) => void
  onQueueStarted: () => void
}

/**
 * Run-plan composer: model/benchmark pickers, run settings, start/queue
 * dispatch and the pause/resume/halt controls for the active run.
 */
export function useRunComposer({ setRunMsg, controlBusy, setControlBusy, onQueueStarted }: UseRunComposerOptions) {
  const dispatch = useAppDispatch()
  const connection = useAppSelector(s => s.connection)
  const activeRunId = useAppSelector(s => s.activeRunId)
  // Subscribe to the poll sub-slices this page renders instead of the whole
  // payload: telemetry/active_runs/resume_queue updates no longer re-render it.
  const runProgress = useAppSelector(s => s.runStatus?.run_progress, shallowEqual)
  const liveTurn = useAppSelector(s => s.runStatus?.live_turn, shallowEqual)
  const dockerWait = useAppSelector(s => s.runStatus?.docker_wait, shallowEqual)
  const reasoningNotice = useAppSelector(s => s.runStatus?.run_progress?.reasoning_notice, shallowEqual)
  const activeRunOverride = useAppSelector(s => s.runStatus?.active_run_override)
  const pendingRerun = useAppSelector(s => s.pendingRerun)
  const runDefaults = useAppSelector(s => s.settings.runDefaults)
  const { toast } = useToast()

  const [benchmarks, setBenchmarks] = useState<BenchMeta[]>([])
  const [selectedBenchmarks, setSelectedBenchmarks] = useState<string[]>([])
  // Run defaults come from Settings (initial values only — per-run edits stay local).
  const [quickTest, setQuickTest] = useState(() => runDefaults.quickTest)
  const [temperature, setTemperature] = useState(() => runDefaults.temperature)
  const [useCustomTemp, setUseCustomTemp] = useState(() => runDefaults.useCustomTemp)
  const [maxTokens, setMaxTokens] = useState(() => runDefaults.maxTokens)
  const [systemPrompt, setSystemPrompt] = useState(() => runDefaults.systemPrompt)
  // Launch-time annotation saved on every run row this plan creates.
  const [runNotes, setRunNotes] = useState('')
  const [contextWindow, setContextWindow] = useState('N/A')
  const [modelQuant, setModelQuant] = useState('')
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [disableRepDetection, setDisableRepDetection] = useState(() => runDefaults.disableRepDetection)
  const [contextLength, setContextLength] = useState(() => runDefaults.contextLength)
  const [streamTimeout, setStreamTimeout] = useState(() => runDefaults.streamTimeout ?? 300)
  const [streamRetries, setStreamRetries] = useState(() => runDefaults.streamRetries ?? 1)
  const [pauseOnNoAnswer, setPauseOnNoAnswer] = useState(() => runDefaults.pauseOnNoAnswer ?? false)
  // Aider Polyglot (Native): toggle upstream auto_lint. Defaults to the
  // run-default aiderAutoLint setting (ON by default); OFF deviates from
  // upstream Polyglot and is noted in UI.
  const [aiderAutoLint, setAiderAutoLint] = useState(() => runDefaults.aiderAutoLint ?? true)
  const [benchSearch, setBenchSearch] = useState('')
  const [categoryFilter, setCategoryFilter] = useState('All')
  const [modelSearch, setModelSearch] = useState('')
  const [selectedModels, setSelectedModels] = useState<string[]>([])
  // One model + this off = plain run/batch against the already-loaded model.
  // Multiple models always use the load → run → unload queue; this opt-in lets
  // a single model use the same lifecycle explicitly.
  const [loadModels, setLoadModels] = useState(false)
  const [liveOverride, setLiveOverride] = useState<api.DisplayStatus | null>(null)
  /** Run id + creation time + the payload seen at refresh time, so only a
   *  genuinely newer poll tick for that run supersedes a manual snapshot. */
  const liveOverrideMetaRef = useRef<{ runId: number; ts: number; seenProgress: api.PollResponse['run_progress'] | null } | null>(null)
  const [starting, setStarting] = useState(false)
  const [haltConfirmOpen, setHaltConfirmOpen] = useState(false)
  const [errorDialog, setErrorDialog] = useState<{ open: boolean; title: string; description: ReactNode; actions?: DialogAction[] }>({ open: false, title: '', description: '' })
  const [scheduleOpen, setScheduleOpen] = useState(false)
  const [dockerReady, setDockerReady] = useState<boolean | null>(null)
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
    if (!runProgress) return
    // A fresh poll payload supersedes the manual snapshot for the same run.
    // When polls stall there is no new payload, so the refresh stays useful.
    // Comparing the progress object captured at refresh time avoids clearing
    // an override because of an older response that was already in flight.
    const meta = liveOverrideMetaRef.current
    if (meta && runProgress !== meta.seenProgress && meta.ts <= Date.now()) {
      const payloadRunId = activeRunOverride ?? liveTurn?.run_id ?? activeRunId ?? null
      if (payloadRunId == null || payloadRunId === meta.runId) {
        liveOverrideMetaRef.current = null
        setLiveOverride(null)
      }
    }
    // Terminal states clear the live override; previously this compared the whole
    // poll response against status strings (always false), so it never ran.
    const terminal = runProgress.status_md && ['COMPLETED', 'FAILED', 'HALTED'].some(s => runProgress.status_md?.includes(s))
    if (terminal) {
      liveOverrideMetaRef.current = null
      setLiveOverride(null)
    }
  }, [runProgress, activeRunOverride, liveTurn, activeRunId])

  async function handleRefresh() {
    if (!activeRunId) return
    try {
      const d = await api.getRunStatus(activeRunId)
      liveOverrideMetaRef.current = { runId: activeRunId, ts: Date.now(), seenProgress: runProgress ?? null }
      setLiveOverride({
        status: d.status,
        accuracy: d.accuracy_display || `${d.accuracy}%`, avg_tps: `${d.avg_tps} t/s`, avg_ttft: `${d.avg_ttft} s`,
        token_stats: (() => { const tk = (d.thinking_tokens || 0) + (d.response_tokens || 0); const tp = tk ? Math.round((d.thinking_tokens||0)/tk*100):0; const rp = tk ? 100 - tp : 0; return `🧠 ${tp}% · 💬 ${rp}% · Σ ${tk}` })(),
        progress: d.total_samples ? d.current_index / d.total_samples : 0,
      })
    } catch (e) {
      toast({ title: 'Status refresh failed', description: errorMessage(e, 'Could not load the latest run status.'), variant: 'error' })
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

  useEffect(() => { api.getDockerStatus().then(s => { if (mountedRef.current) setDockerReady(!!s.image_exists) }).catch(() => { if (mountedRef.current) setDockerReady(null) }) }, [])

  const localRunStatus: api.DisplayStatus | null = runProgress ? {
    status: runProgress.status_md || '', accuracy: runProgress.accuracy || '0%', avg_tps: runProgress.avg_tps || '—', avg_ttft: runProgress.avg_ttft || '—', token_stats: runProgress.token_stats || '—', progress: runProgress.progress || 0,
  } : null
  const displayStatus = liveOverride || localRunStatus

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
  const selBenchMeta = benchmarks.find(b => b.name === selectedBenchmarks[0])
  const planLabel = !selectedModels.length || !selectedBenchmarks.length
    ? 'Select models and benchmarks to build a run plan'
    : execKind === 'queue'
    ? `Model queue — ${selectedModels.length} model${selectedModels.length === 1 ? '' : 's'} × ${selectedBenchmarks.length} benchmark${selectedBenchmarks.length === 1 ? '' : 's'} (${runCount} runs, loads/unloads each model)`
    : execKind === 'batch'
      ? `Batch — 1 model × ${selectedBenchmarks.length} benchmarks (${runCount} runs, sequential)`
      : `Single run — 1 model × 1 benchmark`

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
          if (issues.some(i => i.action === 'install_dataset')) actions.push({ label: 'Install datasets', variant: 'soft', onClick: async () => { closeError(); try { await api.installAllDatasets(); toast({ title: 'Install started', description: 'Datasets installing in background.', variant: 'success' }) } catch (e){ toast({ title:'Install failed', description: errorMessage(e), variant:'error'}) } } })
          if (issues.some(i => i.action === 'download_runtime')) actions.push({ label: 'Build Docker image', variant: 'soft', onClick: async () => { closeError(); try { const r = await api.downloadRuntimes(); toast({ title:'Docker', description:r.status, variant:'success'}) } catch(e){ toast({ title:'Build failed', description: errorMessage(e), variant:'error'}) } } })
          openError('Cannot start', (<div className="space-y-2"><p className="text-sm">Resolve these first:</p><ul className="list-disc pl-5 space-y-1 text-sm">{issues.map((i,idx)=><li key={idx}>{i.message}</li>)}</ul></div>), actions.length? actions: undefined)
          return
        }
      } catch (e) {
        // Degraded check, not a silent pass — the start still proceeds with a
        // visible warning so a broken readiness endpoint can't hide missing data.
        toast({ title: 'Readiness check unavailable', description: errorMessage(e, 'Starting without a preflight check.'), variant: 'warning' })
      }
      const common = {
        api_url: connection.apiUrl, api_key: connection.apiKey,
        temperature: useCustomTemp ? temperature : undefined,
        max_tokens: maxTokens, system_prompt: systemPrompt, notes: runNotes.trim() || undefined, quick_test: quickTest,
        disable_repetition_detection: disableRepDetection,
        context_length: contextLength, stream_timeout: streamTimeout, stream_retries: streamRetries,
        pause_on_no_answer: pauseOnNoAnswer, aider_auto_lint: aiderAutoLint,
      }
      try {
        if (execKind === 'queue') {
          const r = await api.startModelQueue({ models: selectedModels, benchmarks: selectedBenchmarks, ...common })
          // A locally started queue is a fresh completion candidate even if the
          // previous queue ended terminal moments ago.
          onQueueStarted()
          setRunNotes('')
          dispatch({ type: 'SET_ACTIVE_RUN_ID', payload: null }); dispatch({ type: 'SET_ACTIVE_BATCH_ID', payload: null }); setRunMsg(r.message)
        } else if (execKind === 'batch') {
          const r = await api.startBatch({ model: selectedModels[0], benchmarks: selectedBenchmarks, ...common })
          setRunNotes('')
          if (r.run_id) dispatch({ type:'SET_ACTIVE_RUN_ID', payload:r.run_id}); if (r.batch_id) dispatch({ type:'SET_ACTIVE_BATCH_ID', payload:r.batch_id}); setRunMsg(r.message)
        } else {
          const r = await api.startRun({ model: selectedModels[0], benchmark: selectedBenchmarks[0], ...common })
          setRunNotes('')
          dispatch({ type:'SET_ACTIVE_RUN_ID', payload:r.run_id}); dispatch({ type:'SET_ACTIVE_BATCH_ID', payload:null}); setRunMsg(r.message)
        }
      } catch (e) { openError('Failed to start', errorMessage(e)) }
    } finally {
      setStarting(false)
    }
  }

  async function handlePause(){ if(!activeRunId) return; setControlBusy('pause'); try{ const r=await api.pauseRun(activeRunId); setRunMsg(r.status)}catch{ setRunMsg('Pause failed')} finally{ setControlBusy(null) } }
  async function handleResume(){ if(!activeRunId) return; setControlBusy('resume'); try{ const r=await api.resumeRun(activeRunId,{ api_url:connection.apiUrl, api_key:connection.apiKey, temperature: useCustomTemp? temperature:undefined, max_tokens:maxTokens, system_prompt:systemPrompt, notes: runNotes.trim() || undefined, quick_test:quickTest, disable_repetition_detection:disableRepDetection, context_length:contextLength, stream_timeout:streamTimeout, stream_retries:streamRetries, pause_on_no_answer:pauseOnNoAnswer, aider_auto_lint:aiderAutoLint}); setRunMsg(r.status)}catch{ setRunMsg('Resume failed')} finally{ setControlBusy(null) } }
  async function handleHalt(){ if(!activeRunId) return; setControlBusy('halt'); try{ const r=await api.haltRun(activeRunId); setRunMsg(r.status)}catch{ setRunMsg('Halt failed')} finally{ setControlBusy(null) } }

  return {
    connection, benchmarks, selectedBenchmarks, setSelectedBenchmarks, selectedModels,
    quickTest, setQuickTest, temperature, setTemperature, useCustomTemp, setUseCustomTemp,
    maxTokens, setMaxTokens, systemPrompt, setSystemPrompt, runNotes, setRunNotes, showAdvanced, setShowAdvanced,
    disableRepDetection, setDisableRepDetection, contextLength, setContextLength,
    streamTimeout, setStreamTimeout, streamRetries, setStreamRetries,
    pauseOnNoAnswer, setPauseOnNoAnswer, aiderAutoLint, setAiderAutoLint,
    benchSearch, setBenchSearch, categoryFilter, setCategoryFilter,
    modelSearch, setModelSearch, loadModels, setLoadModels,
    contextWindow, modelQuant, dockerReady,
    categories, filteredBenches, needsDocker, needsVision, needsDockerPartial,
    useQueue, execKind, runCount, selBenchMeta, planLabel,
    moveBenchmark, moveModel, sortBenchmarksAZ, sortModelsAZ,
    toggleModel, selectAllModels, clearModels,
    starting, handleStart,
    activeRunId, displayStatus, liveTurn, dockerWait, reasoningNotice, runProgress, handleRefresh,
    handlePause, handleResume, handleHalt,
    controlBusy, haltConfirmOpen, setHaltConfirmOpen,
    errorDialog, setErrorDialog, openError, closeError,
    scheduleOpen, setScheduleOpen,
  }
}

export type RunComposerController = ReturnType<typeof useRunComposer>
