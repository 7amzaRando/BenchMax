import { useEffect, useRef, type RefObject } from 'react'
import * as api from './api'
import type { HardwareMetrics, PollResponse } from './api'
import { useAppDispatch, useAppSelector, useAppStore } from './context'
import { isDarkTheme, THEME_STORAGE_KEY, LAST_DARK_KEY, LAST_LIGHT_KEY } from './themes'
import { useToast } from './toast'

type ToastFn = (message: { title?: string; description?: string; variant?: 'default' | 'success' | 'error' | 'warning' }) => void

/** Strip markdown emphasis so toast/notification bodies read cleanly. */
function sanitizeStatusMd(s: string): string {
  return s.replace(/\*/g, '').replace(/\s+/g, ' ').trim()
}

const ACTIVE_RUN_STATUSES = /^(RUNNING|PAUSED|PENDING|QUEUED)$/
const TERMINAL_RUN_STATUSES = /^(COMPLETED|FAILED|HALTED)$/
/** Dedupe sets only need to remember recent terminal events — never grow forever. */
const NOTIFY_DEDUPE_MAX = 200

function addCapped(set: Set<string>, key: string) {
  set.add(key)
  if (set.size > NOTIFY_DEDUPE_MAX) {
    const oldest = set.values().next().value
    if (oldest !== undefined) set.delete(oldest)
  }
}

/** One hardware-history point from either telemetry source (SSE tick or REST). */
function hardwareTickFromMetrics(m: HardwareMetrics) {
  return {
    cpu: m.cpu_percent || 0,
    ram: m.ram_percent || 0,
    gpu: m.gpu_available ? (m.gpu_load || 0) : 0,
    vram: m.gpu_available ? (m.vram_percent || 0) : 0,
  }
}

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
  const store = useAppStore()
  const dispatch = useAppDispatch()
  const { toast } = useToast()
  // Subscribe only to values the polling loop actually acts on. Hardware ticks
  // change sparkData/runStatus but must not re-render the whole app shell.
  const activeRunId = useAppSelector(s => s.activeRunId)
  const activeBatchId = useAppSelector(s => s.activeBatchId)
  const runPollMs = useAppSelector(s => s.settings.runPollMs)
  const notifyOnRunComplete = useAppSelector(s => s.settings.notifyOnRunComplete)
  const telemetryPaused = useAppSelector(s => s.telemetryPaused)
  const mountedRef = useRef(true)
  const activeRunIdRef = useRef(activeRunId)
  const activeBatchIdRef = useRef(activeBatchId)
  const runPollMsRef = useRef(runPollMs)
  const notifyOnRunCompleteRef = useRef(notifyOnRunComplete)
  const telemetryPausedRef = useRef(telemetryPaused)
  const toastRef = useRef(toast)
  const notifiedRunsRef = useRef(new Set<string>())
  const notifiedBatchesRef = useRef(new Set<string>())
  /** Set by the SSE loop; the id-change effect calls it to reconnect promptly. */
  const reconnectRef = useRef<(() => void) | null>(null)
  /** Set by the main effect; runPollMs changes retime the REST fallback. */
  const restartPollRef = useRef<(() => void) | null>(null)

  useEffect(() => {
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])

  useEffect(() => {
    activeRunIdRef.current = activeRunId
    activeBatchIdRef.current = activeBatchId
    notifyOnRunCompleteRef.current = notifyOnRunComplete
    telemetryPausedRef.current = telemetryPaused
    toastRef.current = toast
  })

  useEffect(() => {
    runPollMsRef.current = Math.min(10000, Math.max(1000, runPollMs || 3000))
    // Retime a running REST fallback interval immediately (the setting says
    // "applies instantly", but the interval captured its period at creation).
    restartPollRef.current?.()
  }, [runPollMs])

  useEffect(() => {
    // SSE payloads carry the same telemetry dict as GET /api/telemetry, so the
    // hardware chart is fed from the stream tick and the separate 3s HTTP
    // poller stands down (see useHardwarePolling). REST-only mode still uses
    // its own hardware tick; never append from both sources at once.
    function handlePollData(data: PollResponse, source: 'sse' | 'http') {
      if (!mountedRef.current) return
      dispatch({ type: 'SET_RUN_STATUS', payload: data })
      if (data.telemetry) {
        if (source === 'sse' && !telemetryPausedRef.current) {
          dispatch({ type: 'APPEND_HARDWARE_TICK', payload: hardwareTickFromMetrics(data.telemetry) })
        }
        // Read the latest spark history from the store instead of keeping a
        // render-time copy: a hardware tick must not re-render this hook.
        const currentSparks = store.getSnapshot().sparkData
        dispatch({ type: 'SET_SPARK_DATA', payload: [...currentSparks.slice(-14), {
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
          addCapped(notifiedRunsRef.current, key)
          if (terminalRunId != null) {
            // Also record the id-less fallback key: the idle-clear above drops
            // activeRunId, so a repeat of the same terminal poll would otherwise
            // re-notify under the fallback key.
            addCapped(notifiedRunsRef.current, `run:${trackedBatchId ?? 'single'}:${terminal}:${rp.active_task || rp.accuracy || ''}`)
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
            addCapped(notifiedBatchesRef.current, trackedBatchId)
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
    let pollInFlight = false
    let watchdog: ReturnType<typeof setTimeout> | null = null
    let useSSE = typeof EventSource !== 'undefined'
    let lastRunId: number | null = activeRunIdRef.current
    let lastBatchId: string | null = activeBatchIdRef.current
    // SSE failure backoff: each consecutive onerror doubles the cooldown
    // (1s → 2s → 4s … 60s cap). If SSE never connects at all (e.g. the
    // server is LAN-gated and EventSource can't send the Bearer token),
    // stop retrying entirely and settle on polling — a 1s reconnect storm
    // helps nobody.
    let sseFailCount = 0
    let sseConnectedOnce = false
    let sseDisabled = false
    let sseCooldownUntil = 0

    function clearWatchdog() {
      if (watchdog) { clearTimeout(watchdog); watchdog = null }
    }

    /** Only scheduled during reconnect/error windows — never a forever-1s tick. */
    function scheduleSseRetry(delayMs = 0) {
      clearWatchdog()
      const wait = Math.max(delayMs, sseCooldownUntil - Date.now(), 0)
      watchdog = setTimeout(() => {
        watchdog = null
        if (!mountedRef.current || !useSSE || sseDisabled || document.hidden) return
        if (!es && Date.now() >= sseCooldownUntil) startSSE()
      }, wait)
    }

    function fallbackToPolling() {
      es?.close(); es = null
      if (pollInterval) { clearInterval(pollInterval); pollInterval = null }
      startPollFallback()
      dispatch({ type: 'SET_SSE_ACTIVE', payload: false })
    }

    function startPollFallback() {
      if (pollInterval) return
      pollInterval = setInterval(async () => {
        // In-flight guard: a slow poll (DB aggregates + telemetry) could
        // otherwise overlap, and an older response landing last reverts
        // status/progress to stale values.
        if (!mountedRef.current || pollInFlight) return
        pollInFlight = true
        const curRunId = activeRunIdRef.current
        // No early return when idle: the id-less poll carries active_runs
        // so this client can discover CLI/MCP-started runs.
        try {
          const data = await api.poll(curRunId || undefined)
          handlePollData(data, 'http')
        } catch (err) {
          console.warn('Poll failed:', err)
        } finally {
          pollInFlight = false
        }
      }, runPollMsRef.current)
    }

    restartPollRef.current = () => {
      if (!pollInterval) return
      clearInterval(pollInterval)
      pollInterval = null
      startPollFallback()
    }

    function startSSE() {
      if (sseDisabled) return
      if (Date.now() < sseCooldownUntil) return
      if (es) { es.close(); es = null }
      const curRunId = activeRunIdRef.current
      lastRunId = curRunId
      lastBatchId = activeBatchIdRef.current
      // SSE also connects when idle (no active_run_id query) — the stream
      // payload includes active_runs for external-run discovery.
      try {
        es = new EventSource(api.pollStreamUrl(curRunId || undefined))
        if (pollInterval) { clearInterval(pollInterval); pollInterval = null }
        es.onmessage = (ev) => {
          try {
            const data = JSON.parse(ev.data) as PollResponse
            // Healthy stream: no watchdog needed and HTTP hardware polling
            // stands down because this payload carries the telemetry tick.
            clearWatchdog()
            sseFailCount = 0
            sseConnectedOnce = true
            dispatch({ type: 'SET_SSE_ACTIVE', payload: true })
            handlePollData(data, 'sse')
          } catch { /* ignore parse */ }
        }
        // The backend sends `event: error\ndata: {"error":"poll failed"}` when
        // its own poll fails. Named events fire neither `onmessage` nor the
        // built-in `onerror`, so without this listener the stream silently
        // stalls with sseActive=true and no REST fallback.
        es.addEventListener('error', (ev: Event) => {
          const raw = (ev as MessageEvent<string>).data
          if (typeof raw !== 'string' || !raw.trim()) {
            // No payload — a transport error (the browser fires onerror too).
            // Leave it to the built-in backoff path; don't double-handle it.
            return
          }
          // Server-reported failure: switch to REST now. Do not run the
          // transport backoff/disable logic — the stream itself was healthy.
          fallbackToPolling()
        })
        es.onerror = () => {
          fallbackToPolling()
          sseFailCount += 1
          if (sseFailCount >= 5 && !sseConnectedOnce) {
            // SSE never worked here — settle on polling for the session.
            if (!sseDisabled) {
              sseDisabled = true
              clearWatchdog()
              console.info('Live stream unavailable (SSE never connected) — using polling.')
            }
            return
          }
          const backoff = Math.min(60000, 1000 * 2 ** Math.min(sseFailCount - 1, 6))
          sseCooldownUntil = Date.now() + backoff
          scheduleSseRetry(backoff)
        }
      } catch {
        dispatch({ type: 'SET_SSE_ACTIVE', payload: false })
        startPollFallback()
      }
    }

    // Reconnect with a new active_run_id immediately on run/batch switch —
    // driven by the id-change effect below, not a perpetual interval.
    reconnectRef.current = () => {
      if (!useSSE || sseDisabled || !mountedRef.current || document.hidden) return
      const curRun = activeRunIdRef.current
      const curBatch = activeBatchIdRef.current
      if (es && (curRun !== lastRunId || curBatch !== lastBatchId)) {
        es.close(); es = null
        startSSE()
      } else if (!es) {
        scheduleSseRetry(0)
      }
    }

    // Close SSE when tab hidden to save DB hits; reopen on visible
    const onVis = () => {
      if (document.hidden) {
        es?.close(); es = null
        clearWatchdog()
        dispatch({ type: 'SET_SSE_ACTIVE', payload: false })
        if (pollInterval) { clearInterval(pollInterval); pollInterval = null }
        // Completion notifications are only fired from poll data: if the
        // user asked to be notified, keep a light poll alive while hidden
        // instead of silently never notifying.
        if (notifyOnRunCompleteRef.current) startPollFallback()
      } else if (useSSE) {
        if (pollInterval) { clearInterval(pollInterval); pollInterval = null }
        startSSE()
        // SSE was closed while hidden; if it cannot come back up (e.g. the
        // server is LAN-gated and EventSource can't carry the Bearer token),
        // restart the 3s poll instead of stalling all live updates.
        if (!es) {
          startPollFallback()
          scheduleSseRetry(0)
        }
      } else {
        // Non-SSE environments (no EventSource): restore the poll too.
        startPollFallback()
      }
    }
    document.addEventListener('visibilitychange', onVis)

    // Initial mode: try SSE, fallback to polling
    if (useSSE) startSSE()
    else startPollFallback()

    return () => {
      reconnectRef.current = null
      restartPollRef.current = null
      document.removeEventListener('visibilitychange', onVis)
      clearWatchdog()
      if (es) es.close()
      if (pollInterval) clearInterval(pollInterval)
    }
  }, [])

  useEffect(() => {
    reconnectRef.current?.()
  }, [activeRunId, activeBatchId])
}

/**
 * Server health check polling — runs every 30s.
 */
export function useHealthPolling() {
  const dispatch = useAppDispatch()
  const configuredMs = useAppSelector(s => s.settings.healthPollMs)
  const healthPollMs = Math.min(120000, Math.max(15000, configuredMs || 30000))

  useEffect(() => {
    // Drop a slow health response that lands after a newer check's.
    let seq = 0
    const check = async () => {
      const mine = ++seq
      try {
        await api.health()
        if (mine === seq) dispatch({ type: 'SET_SERVER_ONLINE', payload: true })
      } catch {
        if (mine === seq) dispatch({ type: 'SET_SERVER_ONLINE', payload: false })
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
  const dispatch = useAppDispatch()
  const telemetryPaused = useAppSelector(s => s.telemetryPaused)
  // Auto-pause (tab hidden) is tracked separately from a manual pause —
  // whichever way the pause was dispatched, state is the source of truth.
  const pausedRef = useRef(telemetryPaused)
  const autoPausedRef = useRef(false)

  useEffect(() => { pausedRef.current = telemetryPaused }, [telemetryPaused])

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
 * Hardware telemetry history — SSE-fed when the live stream is healthy,
 * HTTP-polled only as a fallback (REST-only mode / SSE unavailable).
 * Persists history in context so the Hardware tab never resets on navigation.
 * Respects user-initiated pause but ignores internal tab switches.
 */
export function useHardwarePolling() {
  const dispatch = useAppDispatch()
  const telemetryPaused = useAppSelector(s => s.telemetryPaused)
  const sseActive = useAppSelector(s => s.sseActive)
  const configuredMs = useAppSelector(s => s.settings.hardwarePollMs)
  const pausedRef = useRef(telemetryPaused)
  const mountedRef = useRef(true)
  const hardwarePollMs = Math.min(30000, Math.max(1000, configuredMs || 3000))

  useEffect(() => { pausedRef.current = telemetryPaused }, [telemetryPaused])
  useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false } }, [])

  useEffect(() => {
    // SSE payloads already carry telemetry (useRunPolling appends the tick) —
    // a second HTTP poller here would double every chart point.
    if (sseActive) return
    let lastWarn = 0
    // An in-flight REST tick must not land after SSE takes over: it would
    // append a stale duplicate point next to the stream's first tick.
    let cancelled = false
    let inFlight = false
    const tick = async () => {
      if (!mountedRef.current || pausedRef.current || inFlight) return
      inFlight = true
      try {
        const t = await api.getTelemetry()
        inFlight = false
        if (cancelled || !mountedRef.current || pausedRef.current) return
        dispatch({ type: 'APPEND_HARDWARE_TICK', payload: hardwareTickFromMetrics(t) })
      } catch (err) {
        inFlight = false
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
    return () => { cancelled = true; clearInterval(id) }
  }, [dispatch, hardwarePollMs, sseActive])
}

/**
 * Theme synchronization — stamps <html> with the active theme.
 * Dark-family themes also carry the `dark` class so Tailwind `dark:` variants keep working.
 */
export function useThemeSync() {
  const theme = useAppSelector(s => s.theme)

  useEffect(() => {
    const html = document.documentElement
    const dark = isDarkTheme(theme)
    html.dataset.theme = theme
    html.classList.toggle('dark', dark)
    try {
      localStorage.setItem(THEME_STORAGE_KEY, theme)
      localStorage.setItem(dark ? LAST_DARK_KEY : LAST_LIGHT_KEY, theme)
    } catch { /* storage unavailable — theme just won't persist */ }
  }, [theme])
}

/**
 * Settings persistence — writes state.settings to localStorage on change.
 * Secrets are never part of settings (keys stay memory- or server-side).
 */
export function useSettingsSync() {
  const settings = useAppSelector(s => s.settings)

  useEffect(() => {
    try {
      localStorage.setItem('benchmax-settings', JSON.stringify(settings))
    } catch { /* storage full or unavailable — settings just won't persist */ }
  }, [settings])
}

/**
 * Document title sync with run progress.
 */
export function useTitleSync() {
  const progress = useAppSelector(s => s.runStatus?.run_progress)
  const activeRunId = useAppSelector(s => s.activeRunId)

  useEffect(() => {
    if (progress && activeRunId && progress.status_md?.includes('RUNNING')) {
      const pct = Math.round((progress.progress || 0) * 100)
      document.title = `[${pct}%] ${progress.active_task || 'Run'} — BenchMax`
    } else {
      document.title = 'BenchMax'
    }
  }, [progress, activeRunId])
}

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(', ')

/**
 * Minimal modal focus trap for the app's custom dialogs: move focus inside on
 * open, cycle Tab/Shift+Tab within the dialog, and restore the previous focus
 * on close. Keeps the existing markup/backdrop/Escape behavior untouched.
 */
export function useDialogFocusTrap(ref: RefObject<HTMLElement | null>, active: boolean) {
  useEffect(() => {
    if (!active) return
    const root = ref.current
    if (!root) return
    const previous = document.activeElement as HTMLElement | null
    const focusables = () => Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR))
    root.focus()

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Tab') return
      const items = focusables()
      if (items.length === 0) {
        e.preventDefault()
        root.focus()
        return
      }
      const first = items[0]
      const last = items[items.length - 1]
      const current = document.activeElement as HTMLElement | null
      if (!root.contains(current)) {
        e.preventDefault()
        ;(e.shiftKey ? last : first).focus()
      } else if (current === root && e.shiftKey) {
        e.preventDefault()
        last.focus()
      } else if (e.shiftKey && current === first) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && current === last) {
        e.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('keydown', onKeyDown, true)
    return () => {
      document.removeEventListener('keydown', onKeyDown, true)
      previous?.focus?.()
    }
  }, [active, ref])
}

/**
 * Keyboard shortcuts.
 */
export function useKeyboardShortcuts() {
  const dispatch = useAppDispatch()
  const showShortcuts = useAppSelector(s => s.showShortcuts)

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
      // Cmd works alongside Ctrl so the advertised ⌘ labels are truthful on macOS.
      const mod = e.ctrlKey || e.metaKey

      if (mod && e.key >= '1' && e.key <= '6') {
        e.preventDefault()
        const tabs = ['connection', 'run', 'hardware', 'history', 'leaderboard', 'settings']
        dispatch({ type: 'SET_ACTIVE_TAB', payload: tabs[parseInt(e.key) - 1] })
      }
      if (e.key === '?') {
        dispatch({ type: 'SET_SHOW_SHORTCUTS', payload: !showShortcuts })
      }
      if (mod && e.key === 'Enter') {
        e.preventDefault()
        findActionButton(/^Start/)?.click()
      }
      if (e.key === 'Escape') {
        dispatch({ type: 'SET_SHOW_SHORTCUTS', payload: false })
      }
      if (mod && e.key === '.') {
        e.preventDefault()
        findActionButton(/^(Halt|Stop)/)?.click()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [dispatch, showShortcuts])
}
