import { createContext, useCallback, useContext, useMemo, useRef, useSyncExternalStore, type ReactNode } from 'react'
import type { PollResponse, ModelMetadata } from './api'
import { isThemeId, THEME_STORAGE_KEY, type ThemeId } from './themes'
import { shallowEqual } from './utils'

interface ConnectionState {
  apiUrl: string
  apiKey: string
  connected: boolean
  models: string[]
  selectedModel: string
  metadata: Record<string, ModelMetadata>
}

export interface RunDefaults {
  temperature: number
  useCustomTemp: boolean
  maxTokens: number
  systemPrompt: string
  quickTest: boolean
  disableRepDetection: boolean
  contextLength: number
  streamTimeout: number
  streamRetries: number
  pauseOnNoAnswer: boolean
  aiderAutoLint: boolean
}

export interface Settings {
  runDefaults: RunDefaults
  exportFormat: 'CSV' | 'JSON' | 'XLSX'
  runPollMs: number
  hardwarePollMs: number
  healthPollMs: number
  providerUrl: string
  telemetryPausedByDefault: boolean
  updateCheckEnabled: boolean
  notifyOnRunComplete: boolean
}

interface BenchMaxState {
  activeTab: string
  activeRunId: number | null
  activeBatchId: string | null
  /** Run the History tab should reveal (set by Leaderboard's "View"). */
  historyFocusRunId: number | null
  connection: ConnectionState
  runStatus: PollResponse | null
  theme: ThemeId
  telemetryPaused: boolean
  /** True while the SSE poll stream delivers payloads; hardware history then
   *  comes from that tick and the dedicated HTTP hardware poller stands down. */
  sseActive: boolean
  serverOnline: boolean
  sparkData: { cpu: number; gpu: number }[]
  hardwareHistory: { t: number; cpu: number; ram: number; gpu: number; vram: number }[]
  hardwareTick: number
  pendingRerun: { model: string; benchmark: string; params: Record<string, unknown> } | null
  historyRefreshKey: number
  showShortcuts: boolean
  /** Size of the live catalog from GET /api/benchmarks; null until it loads. */
  benchmarkCount: number | null
  settings: Settings
}

export type Action =
  | { type: 'SET_ACTIVE_TAB'; payload: string }
  | { type: 'SET_ACTIVE_RUN_ID'; payload: number | null }
  | { type: 'SET_ACTIVE_BATCH_ID'; payload: string | null }
  | { type: 'SET_HISTORY_FOCUS_RUN'; payload: number | null }
  | { type: 'SET_CONNECTION'; payload: Partial<ConnectionState> }
  | { type: 'SET_RUN_STATUS'; payload: PollResponse | null }
  | { type: 'SET_THEME'; payload: ThemeId }
  | { type: 'SET_TELEMETRY_PAUSED'; payload: boolean }
  | { type: 'SET_SSE_ACTIVE'; payload: boolean }
  | { type: 'SET_SERVER_ONLINE'; payload: boolean }
  | { type: 'SET_SPARK_DATA'; payload: { cpu: number; gpu: number }[] }
  | { type: 'SET_HARDWARE_HISTORY'; payload: { t: number; cpu: number; ram: number; gpu: number; vram: number }[] }
  | { type: 'APPEND_HARDWARE_TICK'; payload: { cpu: number; ram: number; gpu: number; vram: number } }
  | { type: 'SET_PENDING_RERUN'; payload: { model: string; benchmark: string; params: Record<string, unknown> } | null }
  | { type: 'INCREMENT_HISTORY_REFRESH' }
  | { type: 'SET_SHOW_SHORTCUTS'; payload: boolean }
  | { type: 'SET_BENCHMARK_COUNT'; payload: number }
  | { type: 'SET_SETTINGS'; payload: Omit<Partial<Settings>, 'runDefaults'> & { runDefaults?: Partial<RunDefaults> } }
  | { type: 'RESET_SETTINGS' }

const defaultConnection: ConnectionState = {
  apiUrl: 'http://127.0.0.1:1234/v1',
  apiKey: '',
  connected: false,
  models: [],
  selectedModel: '',
  metadata: {},
}

const SETTINGS_KEY = 'benchmax-settings'

// One-time migration from the pre-theme-system key:
//   benchmax-theme-dark=false → light, anything else (or absent) → dark
function loadInitialTheme(): ThemeId {
  if (typeof window === 'undefined') return 'dark'
  try {
    const stored = localStorage.getItem(THEME_STORAGE_KEY)
    if (isThemeId(stored)) return stored
    const legacy = localStorage.getItem('benchmax-theme-dark')
    const migrated: ThemeId = legacy === 'false' ? 'light' : 'dark'
    localStorage.setItem(THEME_STORAGE_KEY, migrated)
    localStorage.removeItem('benchmax-theme-dark')
    return migrated
  } catch {
    return 'dark'
  }
}

export const DEFAULT_SETTINGS: Settings = {
  runDefaults: {
    temperature: 0.0,
    useCustomTemp: false,
    maxTokens: 8192,
    systemPrompt: 'You are a precise AI assistant. Follow instructions exactly. Give direct, concise answers without preamble or explanation.',
    quickTest: false,
    disableRepDetection: false,
    contextLength: 65536,
    streamTimeout: 300,
    streamRetries: 1,
    pauseOnNoAnswer: false,
    aiderAutoLint: true,
  },
  exportFormat: 'CSV',
  runPollMs: 3000,
  hardwarePollMs: 3000,
  healthPollMs: 30000,
  providerUrl: 'http://127.0.0.1:1234/v1',
  telemetryPausedByDefault: false,
  updateCheckEnabled: true,
  notifyOnRunComplete: true,
}

// ── Settings validation ───────────────────────────────────────────────
// Shared by localStorage load and the Settings import, so a hand-edited or
// hostile benchmax-settings.json can't put garbage (NaN strings, 4ms poll
// intervals, negative tokens) into the app. Unknown keys are dropped;
// out-of-range values are clamped; wrong types are ignored (default kept).
const _num = (v: unknown, lo: number, hi: number): number | undefined => {
  const n = typeof v === 'string' ? Number(v) : v
  if (typeof n !== 'number' || !Number.isFinite(n)) return undefined
  return Math.min(hi, Math.max(lo, n))
}
const _bool = (v: unknown): boolean | undefined => (typeof v === 'boolean' ? v : undefined)
const _str = (v: unknown): string | undefined => (typeof v === 'string' ? v : undefined)
const _oneOf = <T extends string>(v: unknown, allowed: readonly T[]): T | undefined =>
  typeof v === 'string' && (allowed as readonly string[]).includes(v) ? (v as T) : undefined
const _url = (v: unknown): string | undefined => {
  const s = _str(v)
  if (s === undefined) return undefined
  const t = s.trim()
  return t === '' || /^https?:\/\//i.test(t) ? t : undefined
}

/** Validate/clamp only the keys present in `input`; returns a partial settings patch. */
export function sanitizeSettingsPatch(input: unknown): Omit<Partial<Settings>, 'runDefaults'> & { runDefaults?: Partial<RunDefaults> } {
  const out: Omit<Partial<Settings>, 'runDefaults'> & { runDefaults?: Partial<RunDefaults> } = {}
  if (!input || typeof input !== 'object') return out
  const i = input as Record<string, unknown>

  const rdIn = (i.runDefaults && typeof i.runDefaults === 'object' ? i.runDefaults : {}) as Record<string, unknown>
  const rd: Partial<RunDefaults> = {}
  const temperature = _num(rdIn.temperature, 0, 2)
  if (temperature !== undefined) rd.temperature = temperature
  const useCustomTemp = _bool(rdIn.useCustomTemp); if (useCustomTemp !== undefined) rd.useCustomTemp = useCustomTemp
  const maxTokens = _num(rdIn.maxTokens, 1, 131072); if (maxTokens !== undefined) rd.maxTokens = Math.round(maxTokens)
  const systemPrompt = _str(rdIn.systemPrompt); if (systemPrompt !== undefined) rd.systemPrompt = systemPrompt.slice(0, 5000)
  const quickTest = _bool(rdIn.quickTest); if (quickTest !== undefined) rd.quickTest = quickTest
  const disableRepDetection = _bool(rdIn.disableRepDetection); if (disableRepDetection !== undefined) rd.disableRepDetection = disableRepDetection
  const contextLength = _num(rdIn.contextLength, 0, 1048576); if (contextLength !== undefined) rd.contextLength = Math.round(contextLength)
  const streamTimeout = _num(rdIn.streamTimeout, 0, 7200); if (streamTimeout !== undefined) rd.streamTimeout = streamTimeout
  const streamRetries = _num(rdIn.streamRetries, 0, 5); if (streamRetries !== undefined) rd.streamRetries = Math.round(streamRetries)
  const pauseOnNoAnswer = _bool(rdIn.pauseOnNoAnswer); if (pauseOnNoAnswer !== undefined) rd.pauseOnNoAnswer = pauseOnNoAnswer
  const aiderAutoLint = _bool(rdIn.aiderAutoLint); if (aiderAutoLint !== undefined) rd.aiderAutoLint = aiderAutoLint
  if (Object.keys(rd).length) out.runDefaults = rd

  const exportFormat = _oneOf(i.exportFormat, ['CSV', 'JSON', 'XLSX'] as const); if (exportFormat !== undefined) out.exportFormat = exportFormat
  const runPollMs = _num(i.runPollMs, 500, 60000); if (runPollMs !== undefined) out.runPollMs = runPollMs
  const hardwarePollMs = _num(i.hardwarePollMs, 1000, 30000); if (hardwarePollMs !== undefined) out.hardwarePollMs = hardwarePollMs
  const healthPollMs = _num(i.healthPollMs, 5000, 120000); if (healthPollMs !== undefined) out.healthPollMs = healthPollMs
  const providerUrl = _url(i.providerUrl); if (providerUrl !== undefined) out.providerUrl = providerUrl
  const telemetryPausedByDefault = _bool(i.telemetryPausedByDefault); if (telemetryPausedByDefault !== undefined) out.telemetryPausedByDefault = telemetryPausedByDefault
  const updateCheckEnabled = _bool(i.updateCheckEnabled); if (updateCheckEnabled !== undefined) out.updateCheckEnabled = updateCheckEnabled
  const notifyOnRunComplete = _bool(i.notifyOnRunComplete); if (notifyOnRunComplete !== undefined) out.notifyOnRunComplete = notifyOnRunComplete
  return out
}

/** Full settings with defaults filled in for anything missing or invalid in `input`. */
export function sanitizeSettings(input: unknown): Settings {
  const patch = sanitizeSettingsPatch(input)
  return {
    ...DEFAULT_SETTINGS,
    ...patch,
    runDefaults: { ...DEFAULT_SETTINGS.runDefaults, ...(patch.runDefaults ?? {}) },
  }
}

function loadSettings(): Settings {
  if (typeof window === 'undefined') return DEFAULT_SETTINGS
  try {
    const raw = localStorage.getItem(SETTINGS_KEY)
    if (!raw) return DEFAULT_SETTINGS
    return sanitizeSettings(JSON.parse(raw))
  } catch {
    return DEFAULT_SETTINGS
  }
}

const loadedSettings = loadSettings()

const initialState: BenchMaxState = {
  activeTab: 'connection',
  activeRunId: null,
  activeBatchId: null,
  historyFocusRunId: null,
  connection: { ...defaultConnection, apiUrl: loadedSettings.providerUrl || defaultConnection.apiUrl },
  runStatus: null,
  theme: loadInitialTheme(),
  telemetryPaused: loadedSettings.telemetryPausedByDefault,
  sseActive: false,
  serverOnline: true,
  sparkData: [],
  hardwareHistory: [],
  hardwareTick: 0,
  pendingRerun: null,
  historyRefreshKey: 0,
  showShortcuts: false,
  benchmarkCount: null,
  settings: loadedSettings,
}

/** Spark arrays are rebuilt on every poll; compare values so an identical tick is a no-op. */
function sameSparks(a: BenchMaxState['sparkData'], b: BenchMaxState['sparkData']): boolean {
  if (a === b) return true
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i++) {
    if (a[i].cpu !== b[i].cpu || a[i].gpu !== b[i].gpu) return false
  }
  return true
}

function reducer(state: BenchMaxState, action: Action): BenchMaxState {
  switch (action.type) {
    case 'SET_ACTIVE_TAB':
      return { ...state, activeTab: action.payload }
    case 'SET_ACTIVE_RUN_ID':
      return { ...state, activeRunId: action.payload }
    case 'SET_ACTIVE_BATCH_ID':
      return { ...state, activeBatchId: action.payload }
    case 'SET_HISTORY_FOCUS_RUN':
      return state.historyFocusRunId === action.payload
        ? state
        : { ...state, historyFocusRunId: action.payload }
    case 'SET_CONNECTION':
      return { ...state, connection: { ...state.connection, ...action.payload } }
    case 'SET_RUN_STATUS':
      // Polls rebuild the payload every tick; keep the previous object (and
      // therefore every selector's cached value) when nothing actually changed.
      return shallowEqual(state.runStatus, action.payload)
        ? state
        : { ...state, runStatus: action.payload }
    case 'SET_THEME':
      return { ...state, theme: action.payload }
    case 'SET_TELEMETRY_PAUSED':
      return { ...state, telemetryPaused: action.payload }
    case 'SET_SSE_ACTIVE':
      return state.sseActive === action.payload ? state : { ...state, sseActive: action.payload }
    case 'SET_SERVER_ONLINE':
      return state.serverOnline === action.payload ? state : { ...state, serverOnline: action.payload }
    case 'SET_SPARK_DATA':
      return sameSparks(state.sparkData, action.payload)
        ? state
        : { ...state, sparkData: action.payload }
    case 'SET_HARDWARE_HISTORY':
      return { ...state, hardwareHistory: action.payload }
    case 'APPEND_HARDWARE_TICK':
      {
        const nextTick = state.hardwareTick + 1
        const next = [...state.hardwareHistory.slice(-149), { t: state.hardwareTick, ...action.payload }]
        return { ...state, hardwareHistory: next, hardwareTick: nextTick }
      }
    case 'SET_PENDING_RERUN':
      return { ...state, pendingRerun: action.payload }
    case 'INCREMENT_HISTORY_REFRESH':
      return { ...state, historyRefreshKey: state.historyRefreshKey + 1 }
    case 'SET_SHOW_SHORTCUTS':
      return { ...state, showShortcuts: action.payload }
    case 'SET_BENCHMARK_COUNT':
      return state.benchmarkCount === action.payload ? state : { ...state, benchmarkCount: action.payload }
    case 'SET_SETTINGS': {
      const { runDefaults, ...rest } = action.payload
      return {
        ...state,
        settings: {
          ...state.settings,
          ...rest,
          runDefaults: { ...state.settings.runDefaults, ...(runDefaults || {}) },
        },
      }
    }
    case 'RESET_SETTINGS':
      return { ...state, settings: DEFAULT_SETTINGS }
    default:
      return state
  }
}

/**
 * External store: the context value is the store itself and never changes, so
 * selector consumers subscribe only to the slices they read. `useApp()` keeps
 * its original whole-state semantics by subscribing to every store change.
 */
interface BenchMaxStore {
  subscribe(listener: () => void): () => void
  getSnapshot(): BenchMaxState
  dispatch(action: Action): void
}

function createStore(seed: BenchMaxState): BenchMaxStore {
  let state = seed
  const listeners = new Set<() => void>()
  return {
    subscribe(listener) {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
    getSnapshot() { return state },
    dispatch(action) {
      const next = reducer(state, action)
      if (next === state) return // no-op reducers don't notify subscribers
      state = next
      listeners.forEach(listener => listener())
    },
  }
}

const BenchMaxContext = createContext<BenchMaxStore | null>(null)

function useStore(): BenchMaxStore {
  const store = useContext(BenchMaxContext)
  if (!store) throw new Error('useApp must be used within BenchMaxProvider')
  return store
}

/** Stable store handle: read the current snapshot without subscribing to it. */
export function useAppStore(): BenchMaxStore {
  return useStore()
}

/** Stable dispatch function — never causes a re-render on its own. */
export function useAppDispatch(): (action: Action) => void {
  return useStore().dispatch
}

/** Original API: re-renders on every store change, unchanged for existing consumers. */
export function useApp(): { state: BenchMaxState; dispatch: (action: Action) => void } {
  const store = useStore()
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot)
  return useMemo(() => ({ state, dispatch: store.dispatch }), [state, store])
}

/**
 * Subscribe to a slice of the state. The selected value is cached by state
 * identity (and selector identity); `isEqual` can keep structurally-equal
 * objects stable, which avoids re-renders on unrelated poll ticks.
 */
export function useAppSelector<T>(
  selector: (state: BenchMaxState) => T,
  isEqual?: (a: T, b: T) => boolean,
): T {
  const store = useStore()
  const selectorRef = useRef(selector)
  const equalityRef = useRef(isEqual)
  selectorRef.current = selector
  equalityRef.current = isEqual

  const cache = useRef<{ state: BenchMaxState; selector: (s: BenchMaxState) => T; value: T } | null>(null)
  const getSelection = useCallback(() => {
    const state = store.getSnapshot()
    const current = cache.current
    if (current && current.state === state && current.selector === selectorRef.current) {
      return current.value
    }
    const next = selectorRef.current(state)
    if (current && (equalityRef.current
      ? equalityRef.current(current.value, next)
      : Object.is(current.value, next))) {
      cache.current = { state, selector: selectorRef.current, value: current.value }
      return current.value
    }
    cache.current = { state, selector: selectorRef.current, value: next }
    return next
  }, [store])

  return useSyncExternalStore(store.subscribe, getSelection, getSelection)
}

export function BenchMaxProvider({ children }: { children: ReactNode }) {
  const storeRef = useRef<BenchMaxStore | null>(null)
  if (!storeRef.current) storeRef.current = createStore(initialState)
  // The provider holds no state in React — only the stable store handle — so
  // a hardware tick never re-renders AppContent or the tab pages.
  return <BenchMaxContext.Provider value={storeRef.current}>{children}</BenchMaxContext.Provider>
}
