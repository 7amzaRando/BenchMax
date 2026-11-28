import { useEffect, useRef } from 'react'
import * as api from './api'
import type { PollResponse } from './api'
import { useApp } from './context'
import { isDarkTheme, THEME_STORAGE_KEY, LAST_DARK_KEY, LAST_LIGHT_KEY } from './themes'
import { useToast } from '@/components/ui/toast-provider'

type ToastFn = (message: { title?: string; description?: string; variant?: 'default' | 'success' | 'error' | 'warning' }) => void

/** Strip markdown emphasis so toast/notification bodies read cleanly. */
function sanitizeStatusMd(s: string): string {
  return s.replace(/\*/g, '').replace(/\s+/g, ' ').trim()
}

const ACTIVE_RUN_STATUSES = /^(RUNNING|PAUSED|PENDING|QUEUED)$/
const TERMINAL_RUN_STATUSES = /^(COMPLETED|FAILED|HALTED)$/

/**
 * Prefer poll's structured `run_progress.status`. Older payloads only carried
 * the human-readable `status_md` ("HumanEval — RUNNING (3/10)"), so fall back
 * to a word match there rather than parsing counts out of the text.
 */
function runProgressStatus(rp: PollResponse['run_progress'] | undefined): string {
  if (!rp) return ''
  if (typeof rp.status === 'string' && rp.status) return rp.status.toUpperCase()
  const m = /(RUNNING|PAUSED|PENDING|QUEUED|COMPLETED|FAILED|HALTED)/.exec(rp.status_md || '')
  return m ? m[1] : ''
}

/**
 * Fire an in-app toast (always) plus a desktop Notification (when permission
 * was granted). Safe to call in any environment — individual channels degrade
 * silently.
 */
function fireRunNotification(
  detail: { title: string; body: string; variant: 'success' | 'error' | 'warning'; tag: string },
  toast: ToastFn,
) {
  if (typeof window === 'undefined') return
  toast({ title: detail.title, description: detail.body, variant: detail.variant })
  try {
    if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
      new Notification(detail.title, { body: detail.body, tag: detail.tag })
    }
  } catch { /* desktop notifications unavailable — toast already fired */ }
}

/**
 * Central polling hook. Runs at 3s intervals when a run/batch is active.
 * Updates runStatus + sparkData via context dispatch.
 */
export function useRunPolling() {
  const { state, dispatch } = useApp()
  const { toast } = useToast()
  const { activeRunId, activeBatchId } = state
  const mountedRef = useRef(true)
  const sparkDataRef = useRef(state.sparkData)
  const activeRunIdRef = useRef(activeRunId)
  const activeBatchIdRef = useRef(activeBatchId)
  const runPollMsRef = useRef(state.settings.runPollMs)
  const notifyOnRunCompleteRef = useRef(state.settings.notifyOnRunComplete)
  const toastRef = useRef(toast)
  const notifiedRunsRef = useRef(new Set<string>())
  const notifiedBatchesRef = useRef(new Set<string>())

  useEffect(() => {
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])

  useEffect(() => {
    sparkDataRef.current = state.sparkData
    activeRunIdRef.current = activeRunId
    activeBatchIdRef.current = activeBatchId
    runPollMsRef.current = Math.min(10000, Math.max(1000, state.settings.runPollMs || 3000))
    notifyOnRunCompleteRef.current = state.settings.notifyOnRunComplete
    toastRef.current = toast
  })

  useEffect(() => {
    function handlePollData(data: PollResponse) {
      if (!mountedRef.current) return
      dispatch({ type: 'SET_RUN_STATUS', payload: data })
      if (data.telemetry) {
        dispatch({ type: 'SET_SPARK_DATA', payload: [...sparkDataRef.current.slice(-14), {
          cpu: data.telemetry.cpu_percent || 0,
          gpu: data.telemetry.gpu_available ? (data.telemetry.gpu_load || 0) : 0,
        }] })
      }
      const trackedRunId = activeRunIdRef.current
      const trackedBatchId = activeBatchIdRef.current
      const ext = data.active_runs ?? []
      const rp = data.run_progress
      const rpStatus = runProgressStatus(rp)
      const isTerminal = TERMINAL_RUN_STATUSES.test(rpStatus)
      const overrideId = typeof data.active_run_override === 'number' ? data.active_run_override : null
      // `active_run_override` means run_progress describes a *different* run
      // (batch hand-off). Treating that run's terminal status as ours would
      // clear an id the user explicitly selected from History.
      const progressIsOurs = overrideId == null || overrideId === trackedRunId
      // Queued/PENDING resumes are invisible in active_runs (backend lists only
      // RUNNING/PAUSED) — the poll payload's resume_queue is the only snapshot.
      const queuedIds = new Set((data.resume_queue ?? []).map(q => q.run_id))
      const trackedActive = trackedRunId != null && ext.some(
        r => r.run_id === trackedRunId && /^(RUNNING|PAUSED)$/.test(r.status))
      const trackedPending = trackedRunId != null && (
        queuedIds.has(trackedRunId)
        || trackedActive
        || (progressIsOurs && /^(PENDING|QUEUED)$/.test(rpStatus))
      )

      // Server-side batch hand-off: switch only to a still-active run, and
      // never away from one the user selected that is still PENDING/queued.
      if (overrideId != null && overrideId !== trackedRunId && !trackedPending && !isTerminal) {
        dispatch({ type: 'SET_ACTIVE_RUN_ID', payload: overrideId })
      }
      // Adopt externally-started runs (CLI/MCP/other browsers) only while this
      // client is idle: an explicit id (Run-tab start / History resume) must
      // never be stolen by the first RUNNING entry in active_runs.
      if (!trackedRunId && !trackedBatchId && ext.length > 0) {
        const pick = ext.find(r => queuedIds.has(r.run_id))
          || ext.find(r => r.status === 'RUNNING')
          || ext[0]
        if (pick && typeof pick.run_id === 'number') {
          dispatch({ type: 'SET_ACTIVE_RUN_ID', payload: pick.run_id })
          if (pick.batch_id) dispatch({ type: 'SET_ACTIVE_BATCH_ID', payload: pick.batch_id })
        }
      }
      const bp = data.batch_progress
      const activeByProgress = !!rp?.status_md && ACTIVE_RUN_STATUSES.test(rpStatus)
      const activeByBatch = !!bp?.batch_id && (bp.total ?? 0) > 0 && (bp.completed ?? 0) < (bp.total ?? 0)
      const activeByRuns = ext.length > 0
      if (!activeByProgress && !activeByBatch && !activeByRuns && !trackedPending && progressIsOurs) {
        // Server is idle — drop stale ids so the sidebar RUN pill and the quick
        // status strip don't linger after a run/batch finishes (poll returns an
        // empty status_md for finished runs, so the COMPLETED check alone never fires).
        // A queued/PENDING resume is not stale: keep it targeted while it waits.
        dispatch({ type: 'SET_ACTIVE_RUN_ID', payload: null })
        dispatch({ type: 'SET_ACTIVE_BATCH_ID', payload: null })
      }
      // Terminal status belongs to our run only when no override redirected
      // the payload to a different one; otherwise leave the user's id alone.
      if (isTerminal && progressIsOurs && !trackedBatchId
          && (trackedRunId == null || !queuedIds.has(trackedRunId))) {
        dispatch({ type: 'SET_ACTIVE_RUN_ID', payload: null })
        dispatch({ type: 'INCREMENT_HISTORY_REFRESH' })
      }
      if (trackedBatchId && bp) {
        if (bp.completed != null && bp.total != null && bp.total > 0 && bp.completed >= bp.total) {
          dispatch({ type: 'SET_ACTIVE_RUN_ID', payload: null })
          dispatch({ type: 'SET_ACTIVE_BATCH_ID', payload: null })
          dispatch({ type: 'INCREMENT_HISTORY_REFRESH' })
        }
      }
      // — Notify exactly once per terminal run / completed batch (guarded by ref Sets) —
      if (isTerminal && rp) {
        const terminal = rpStatus.toLowerCase()
        // When the server redirected progress to another run, that run is the
        // one that finished — not whichever id the user happens to track.
        const terminalRunId = overrideId ?? trackedRunId
        const body = (sanitizeStatusMd(rp.status_md) || rp.accuracy || 'Run finished').slice(0, 160)
        const key = terminalRunId != null
          ? `run:${terminalRunId}:${terminal}`
          : `run:${trackedBatchId ?? 'single'}:${terminal}:${rp.active_task || rp.accuracy || ''}`
        if (!notifiedRunsRef.current.has(key)) {
          notifiedRunsRef.current.add(key)
          if (terminalRunId != null) {
            // Also record the id-less fallback key: the idle-clear above drops
            // activeRunId, so a repeat of the same terminal poll would otherwise
            // re-notify under the fallback key.
            notifiedRunsRef.current.add(`run:${trackedBatchId ?? 'single'}:${terminal}:${rp.active_task || rp.accuracy || ''}`)
          }
          if (notifyOnRunCompleteRef.current) {
            const label = terminalRunId != null ? `Run #${terminalRunId}` : 'Run'
            const title = terminal === 'completed'
              ? `BenchMax — ${label} finished`
              : terminal === 'failed'
                ? `BenchMax — ${label} failed`
                : `BenchMax — ${label} halted`
            const variant: 'success' | 'error' | 'warning' = terminal === 'completed' ? 'success' : terminal === 'failed' ? 'error' : 'warning'
            fireRunNotification({ title, body, variant, tag: `benchmax-run-${terminalRunId ?? 'unknown'}` }, toastRef.current)
          }
        }
      }
      if (trackedBatchId && data.batch_progress) {
        const bprog = data.batch_progress
        if (bprog.completed != null && bprog.total != null && bprog.total > 0 && bprog.completed >= bprog.total) {
          if (!notifiedBatchesRef.current.has(trackedBatchId)) {
            notifiedBatchesRef.current.add(trackedBatchId)
            if (notifyOnRunCompleteRef.current) {
              fireRunNotification({
                title: 'BenchMax — Batch finished',
                body: `${bprog.completed}/${bprog.total} benchmarks`,
                variant: 'success',
                tag: `benchmax-batch-${trackedBatchId}`,
              }, toastRef.current)
            }
          }
        }
      }
    }

    let es: EventSource | null = null
    let pollInterval: ReturnType<typeof setInterval> | null = null
    let useSSE = typeof EventSource !== 'undefined'
    // SSE failure backoff: each consecutive onerror doubles the cooldown
    // (1s → 2s → 4s … 60s cap). If SSE never connects at all (e.g. the
    // server is LAN-gated and EventSource can't send the Bearer token),
    // stop retrying entirely and settle on polling — a 1s reconnect storm
    // helps nobody.
    let sseFailCount = 0
    let sseConnectedOnce = false
    let sseDisabled = false
    let sseCooldownUntil = 0

    function startPollFallback() {
      if (pollInterval) return
      pollInterval = setInterval(async () => {
        if (!mountedRef.current) return
        const curRunId = activeRunIdRef.current
        // No early return when idle: the id-less poll carries active_runs
        // so this client can discover CLI/MCP-started runs.
        try {
          const data = await api.poll(curRunId || undefined)
          handlePollData(data)
        } catch (err) {
          console.warn('Poll failed:', err)
        }
      }, runPollMsRef.current)
    }

    function startSSE() {
      if (sseDisabled) return
      if (Date.now() < sseCooldownUntil) return
      if (es) { es.close(); es = null }
      const curRunId = activeRunIdRef.current
      // SSE also connects when idle (no active_run_id query) — the stream
      // payload includes active_runs for external-run discovery.
      try {
        es = new EventSource(api.pollStreamUrl(curRunId || undefined))
        if (pollInterval) { clearInterval(pollInterval); pollInterval = null }
        es.onmessage = (ev) => {
          try {
            const data = JSON.parse(ev.data) as PollResponse
            sseFailCount = 0
            sseConnectedOnce = true
            handlePollData(data)
          } catch { /* ignore parse */ }
        }
        es.onerror = () => {
          es?.close(); es = null
          if (pollInterval) { clearInterval(pollInterval); pollInterval = null }
          startPollFallback()
          sseFailCount += 1
          if (sseFailCount >= 5 && !sseConnectedOnce) {
            // SSE never worked here — settle on polling for the session.
            if (!sseDisabled) {
              sseDisabled = true
              console.info('Live stream unavailable (SSE never connected) — using polling.')
            }
            return
          }
          const backoff = Math.min(60000, 1000 * 2 ** Math.min(sseFailCount - 1, 6))
          sseCooldownUntil = Date.now() + backoff
          // Retry SSE after the backoff elapses (driven by the 1s watchdog).
        }
      } catch {
        startPollFallback()
      }
    }

    // Close SSE when tab hidden to save DB hits; reopen on visible
    const onVis = () => {
      if (document.hidden) {
        es?.close(); es = null
        if (pollInterval) { clearInterval(pollInterval); pollInterval = null }
      } else if (useSSE) {
        if (pollInterval) { clearInterval(pollInterval); pollInterval = null }
        startSSE()
        // SSE was closed while hidden; if it cannot come back up (e.g. the
        // server is LAN-gated and EventSource can't carry the Bearer token),
        // restart the 3s poll instead of stalling all live updates.
        if (!es) startPollFallback()
      } else {
        // Non-SSE environments (no EventSource): restore the poll too.
        startPollFallback()
      }
    }
    document.addEventListener('visibilitychange', onVis)

    // Initial mode: try SSE, fallback to polling
    if (useSSE) startSSE()
    else startPollFallback()

    // Reconnect SSE when activeRunId/BatchId changes (poll for change every 1s)
    let lastRunId: number | null = activeRunIdRef.current
    let lastBatchId: string | null = activeBatchIdRef.current
    const watchInterval = setInterval(() => {
      if (!useSSE || sseDisabled || !mountedRef.current) return
      const curRun = activeRunIdRef.current
      const curBatch = activeBatchIdRef.current
      // Detect run/batch switch → reconnect SSE with new active_run_id
      if (es && (curRun !== lastRunId || curBatch !== lastBatchId)) {
        es.close(); es = null
        lastRunId = curRun; lastBatchId = curBatch
        if (!document.hidden) startSSE()
        return
      }
      lastRunId = curRun; lastBatchId = curBatch
      if (!es && !document.hidden) {
        startSSE()
      }
    }, 1000)

    return () => {
      document.removeEventListener('visibilitychange', onVis)
      if (es) es.close()
      if (pollInterval) clearInterval(pollInterval)
      clearInterval(watchInterval)
    }
  }, [])
}

/**
 * Server health check polling — runs every 30s.
 */
export function useHealthPolling() {
  const { state, dispatch } = useApp()
  const healthPollMs = Math.min(120000, Math.max(15000, state.settings.healthPollMs || 30000))

  useEffect(() => {
    const check = async () => {
      try {
        await api.health()
        dispatch({ type: 'SET_SERVER_ONLINE', payload: true })
      } catch {
        dispatch({ type: 'SET_SERVER_ONLINE', payload: false })
      }
    }
    check()
    const interval = setInterval(check, healthPollMs)
    return () => clearInterval(interval)
  }, [dispatch, healthPollMs])
}

/**
 * Page visibility → telemetry pause — only pauses when user hasn't manually paused.
 * Hardware history keeps collecting in background; we just pause the *display* throttle,
 * not the global hardware polling, so switching internal tabs never stops collection.
 */
export function useVisibilityPause() {
  const { state, dispatch } = useApp()
  // Auto-pause (tab hidden) is tracked separately from a manual pause —
  // whichever way the pause was dispatched, state is the source of truth.
  const pausedRef = useRef(state.telemetryPaused)
  const autoPausedRef = useRef(false)

  useEffect(() => { pausedRef.current = state.telemetryPaused }, [state.telemetryPaused])

  const setTelemetryPaused = (paused: boolean) => {
    dispatch({ type: 'SET_TELEMETRY_PAUSED', payload: paused })
  }

  // Browser tab hidden → pause telemetry to save battery; internal BenchMax tab switches do NOT pause.
  // A manual pause (however it was dispatched) is never auto-resumed on tab show.
  useEffect(() => {
    const handler = () => {
      if (document.hidden) {
        if (!pausedRef.current) {
          autoPausedRef.current = true
          dispatch({ type: 'SET_TELEMETRY_PAUSED', payload: true })
        }
      } else if (autoPausedRef.current) {
        autoPausedRef.current = false
        dispatch({ type: 'SET_TELEMETRY_PAUSED', payload: false })
      }
    }
    document.addEventListener('visibilitychange', handler)
    return () => document.removeEventListener('visibilitychange', handler)
  }, [dispatch])

  return { setTelemetryPaused }
}

/**
 * Global hardware telemetry polling — runs every 3s regardless of which BenchMax tab is active.
 * Persists history in context so Hardware tab never resets when you navigate away.
 * Respects user-initiated pause (telemetryPaused) but ignores internal tab switches.
 */
export function useHardwarePolling() {
  const { state, dispatch } = useApp()
  const pausedRef = useRef(state.telemetryPaused)
  const mountedRef = useRef(true)
  const hardwarePollMs = Math.min(30000, Math.max(1000, state.settings.hardwarePollMs || 3000))

  useEffect(() => { pausedRef.current = state.telemetryPaused }, [state.telemetryPaused])
  useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false } }, [])

  useEffect(() => {
    let lastWarn = 0
    const tick = async () => {
      if (!mountedRef.current || pausedRef.current) return
      try {
        const t = await api.getTelemetry()
        if (!mountedRef.current || pausedRef.current) return
        dispatch({
          type: 'APPEND_HARDWARE_TICK',
          payload: {
            cpu: t.cpu_percent || 0,
            ram: t.ram_percent || 0,
            gpu: t.gpu_available ? (t.gpu_load || 0) : 0,
            vram: t.gpu_available ? (t.vram_percent || 0) : 0,
          },
        })
      } catch (err) {
        // Telemetry failing silently hides a broken backend — warn, but at
        // most once per 30s so the console isn't flooded.
        if (Date.now() - lastWarn > 30000) {
          console.warn('Hardware telemetry poll failed:', err)
          lastWarn = Date.now()
        }
      }
    }
    tick()
    const id = setInterval(tick, hardwarePollMs)
    return () => clearInterval(id)
  }, [dispatch, hardwarePollMs])
}

/**
 * Theme synchronization — stamps <html> with the active theme.
 * Dark-family themes also carry the `dark` class so Tailwind `dark:` variants keep working.
 */
export function useThemeSync() {
  const { state } = useApp()

  useEffect(() => {
    const html = document.documentElement
    const dark = isDarkTheme(state.theme)
    html.dataset.theme = state.theme
    html.classList.toggle('dark', dark)
    try {
      localStorage.setItem(THEME_STORAGE_KEY, state.theme)
      localStorage.setItem(dark ? LAST_DARK_KEY : LAST_LIGHT_KEY, state.theme)
    } catch { /* storage unavailable — theme just won't persist */ }
  }, [state.theme])
}

/**
 * Settings persistence — writes state.settings to localStorage on change.
 * Secrets are never part of settings (keys stay memory- or server-side).
 */
export function useSettingsSync() {
  const { state } = useApp()

  useEffect(() => {
    try {
      localStorage.setItem('benchmax-settings', JSON.stringify(state.settings))
    } catch { /* storage full or unavailable — settings just won't persist */ }
  }, [state.settings])
}

/**
 * Document title sync with run progress.
 */
export function useTitleSync() {
  const { state } = useApp()

  useEffect(() => {
    const prog = state.runStatus?.run_progress
    if (prog && state.activeRunId && prog.status_md?.includes('RUNNING')) {
      const pct = Math.round((prog.progress || 0) * 100)
      document.title = `[${pct}%] ${prog.active_task || 'Run'} — BenchMax`
    } else {
      document.title = 'BenchMax'
    }
  }, [state.runStatus, state.activeRunId])
}

/**
 * Keyboard shortcuts.
 */
export function useKeyboardShortcuts() {
  const { state, dispatch } = useApp()

  useEffect(() => {
    const isEditableTarget = (t: EventTarget | null): boolean => {
      if (!(t instanceof HTMLElement)) return false
      if (t instanceof HTMLInputElement || t instanceof HTMLTextAreaElement || t instanceof HTMLSelectElement) return true
      if (t.isContentEditable) return true
      return !!t.closest('[contenteditable="true"]')
    }
    const findActionButton = (pattern: RegExp): HTMLButtonElement | undefined =>
      Array.from(document.querySelectorAll('button')).find(b =>
        !b.disabled && pattern.test((b.textContent || '').trim()))

    const handleKeyDown = (e: KeyboardEvent) => {
      if (isEditableTarget(e.target)) return

      if (e.ctrlKey && e.key >= '1' && e.key <= '6') {
        e.preventDefault()
        const tabs = ['connection', 'run', 'hardware', 'history', 'leaderboard', 'settings']
        dispatch({ type: 'SET_ACTIVE_TAB', payload: tabs[parseInt(e.key) - 1] })
      }
      if (e.key === '?') {
        dispatch({ type: 'SET_SHOW_SHORTCUTS', payload: !state.showShortcuts })
      }
      if (e.ctrlKey && e.key === 'Enter') {
        e.preventDefault()
        findActionButton(/^Start/)?.click()
      }
      if (e.key === 'Escape') {
        dispatch({ type: 'SET_SHOW_SHORTCUTS', payload: false })
      }
      if (e.ctrlKey && e.key === '.') {
        e.preventDefault()
        findActionButton(/^(Halt|Stop)/)?.click()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [dispatch, state.showShortcuts])
}
