import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { BenchMaxProvider, useApp } from '@/lib/context'
import {
  useRunPolling, useHealthPolling, useHardwarePolling,
  useTitleSync, useSettingsSync,
} from '@/lib/hooks'
import type { PollResponse } from '@/lib/api'

const toastMock = vi.fn()

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast: toastMock }),
  ToastProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

vi.mock('@/lib/api', () => ({
  poll: vi.fn(),
  pollStreamUrl: vi.fn((id?: number) => `http://test/poll/stream${id ? `?active_run_id=${id}` : ''}`),
  health: vi.fn(() => Promise.resolve({ status: 'ok' })),
  getTelemetry: vi.fn(() => Promise.resolve({
    cpu_percent: 10, ram_used_gb: 4, ram_total_gb: 16, ram_percent: 25,
    gpu_available: true, gpu_name: 'GPU', gpu_load: 30, vram_total_mb: 8192, vram_used_mb: 2048, vram_percent: 25,
  })),
}))

import * as api from '@/lib/api'

class MockEventSource {
  static instances: MockEventSource[] = []
  url: string
  onmessage: ((ev: { data: string; type: string }) => void) | null = null
  onerror: (() => void) | null = null
  closed = false
  private listeners = new Map<string, Array<(ev: { data: string; type: string }) => void>>()
  constructor(url: string) { this.url = url; MockEventSource.instances.push(this) }
  close() { this.closed = true }
  addEventListener(type: string, handler: (ev: { data: string; type: string }) => void) {
    const handlers = this.listeners.get(type) || []
    handlers.push(handler)
    this.listeners.set(type, handlers)
  }
  emit(data: unknown) { this.onmessage?.({ data: JSON.stringify(data), type: 'message' }) }
  /** Deliver a literal SSE frame so named events (e.g. `event: error`) can be tested. */
  emitRaw(frame: string) {
    let type = 'message'
    const data: string[] = []
    for (const line of frame.split(/\r?\n/)) {
      if (line.startsWith('event:')) type = line.slice(6).trim()
      else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''))
    }
    const ev = { type, data: data.join('\n') }
    if (type === 'message') this.onmessage?.(ev)
    else this.listeners.get(type)?.forEach(handler => handler(ev))
  }
  emitNamed(type: string, data: unknown) {
    this.emitRaw(`event: ${type}\ndata: ${typeof data === 'string' ? data : JSON.stringify(data)}\n\n`)
  }
  fail() { this.onerror?.() }
}

function makePoll(overrides: Partial<PollResponse> = {}): PollResponse {
  return {
    telemetry: {
      cpu_percent: 11, ram_used_gb: 4, ram_total_gb: 16, ram_percent: 25,
      gpu_available: true, gpu_name: 'GPU', gpu_load: 22, vram_total_mb: 8192, vram_used_mb: 1024, vram_percent: 12.5,
    },
    run_progress: {
      progress: 0, status_md: '', active_task: '', avg_tps: 0, avg_ttft: 0,
      accuracy: '', token_stats: '',
    },
    batch_progress: {
      progress: 0, status_md: '', eta: '', summary: [], batch_id: '',
      completed: 0, total: 0, current_benchmark: '',
    },
    ...overrides,
  } as PollResponse
}

function Probe() {
  const { state, dispatch } = useApp()
  return (
    <div>
      <span data-testid="activeRunId">{String(state.activeRunId)}</span>
      <span data-testid="activeBatchId">{String(state.activeBatchId)}</span>
      <span data-testid="spark">{state.sparkData.length}</span>
      <span data-testid="refresh">{state.historyRefreshKey}</span>
      <span data-testid="serverOnline">{String(state.serverOnline)}</span>
      <span data-testid="hwLen">{state.hardwareHistory.length}</span>
      <span data-testid="hwTick">{state.hardwareTick}</span>
      <span data-testid="sseActive">{String(state.sseActive)}</span>
      <button onClick={() => dispatch({ type: 'SET_SSE_ACTIVE', payload: true })}>sse-on</button>
      <button onClick={() => dispatch({ type: 'SET_ACTIVE_RUN_ID', payload: 7 })}>set-run-7</button>
      <button onClick={() => dispatch({ type: 'SET_ACTIVE_BATCH_ID', payload: 'batch-abc' })}>set-batch</button>
      <button onClick={() => dispatch({ type: 'SET_SETTINGS', payload: { runPollMs: 5000 } })}>set-poll-5000</button>
      <button onClick={() => dispatch({ type: 'SET_TELEMETRY_PAUSED', payload: true })}>pause-telemetry</button>
    </div>
  )
}

function RunPollingHarness() {
  useRunPolling()
  return <Probe />
}

function BothPollingHarness() {
  useRunPolling()
  useHardwarePolling()
  return <Probe />
}

function withProvider(ui: React.ReactElement) {
  return render(<BenchMaxProvider>{ui}</BenchMaxProvider>)
}

beforeEach(() => {
  localStorage.clear()
  toastMock.mockClear()
  vi.mocked(api.poll).mockReset()
  vi.mocked(api.pollStreamUrl).mockClear()
  vi.mocked(api.health).mockReset().mockResolvedValue({ status: 'ok' } as never)
  vi.mocked(api.getTelemetry).mockClear()
  MockEventSource.instances = []
  document.title = 'BenchMax'
  vi.stubGlobal('EventSource', MockEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('useRunPolling', () => {
  it('opens an SSE stream (not polling) when EventSource is available', () => {
    withProvider(<RunPollingHarness />)
    expect(MockEventSource.instances).toHaveLength(1)
    expect(MockEventSource.instances[0].url).toContain('/poll/stream')
    expect(api.poll).not.toHaveBeenCalled()
  })

  it('dispatches run status and appends spark data on SSE messages', () => {
    withProvider(<RunPollingHarness />)
    const es = MockEventSource.instances[0]
    act(() => { es.emit(makePoll({ run_progress: { ...makePoll().run_progress, status_md: 'RUNNING 3/10' } })) })
    expect(screen.getByTestId('spark').textContent).toBe('1')
  })

  it('starts the REST fallback when the stream sends a named error frame', async () => {
    vi.useFakeTimers()
    vi.mocked(api.poll).mockResolvedValue(makePoll() as never)
    withProvider(<RunPollingHarness />)
    const es = MockEventSource.instances[0]
    act(() => { es.emit(makePoll()) })
    expect(screen.getByTestId('sseActive').textContent).toBe('true')
    // Backend `event: error\ndata: {"error":"poll failed"}` — neither onmessage
    // nor the built-in onerror fires for a named event in a real EventSource.
    act(() => { es.emitRaw('event: error\ndata: {"error":"poll failed"}\n\n') })
    expect(screen.getByTestId('sseActive').textContent).toBe('false')
    await act(async () => { await vi.advanceTimersByTimeAsync(3100) })
    expect(api.poll).toHaveBeenCalled()
  })

  it('falls back to polling when EventSource is undefined', async () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', undefined)
    vi.mocked(api.poll).mockResolvedValue(makePoll() as never)
    withProvider(<RunPollingHarness />)
    await act(async () => { await vi.advanceTimersByTimeAsync(3100) })
    expect(api.poll).toHaveBeenCalled()
  })

  it('settles on polling after 5 SSE failures, at the exact backoff boundaries', async () => {
    vi.useFakeTimers()
    vi.mocked(api.poll).mockResolvedValue(makePoll() as never)
    withProvider(<RunPollingHarness />)
    // Transport backoff doubles: 1s → 2s → 4s → 8s, then the 5th failure
    // (which would have waited 16s) disables SSE for the session.
    for (const wait of [1000, 2000, 4000, 8000]) {
      const es = MockEventSource.instances[MockEventSource.instances.length - 1]
      act(() => { es.fail() })
      const before = MockEventSource.instances.length
      await act(async () => { await vi.advanceTimersByTimeAsync(wait - 1) })
      expect(MockEventSource.instances).toHaveLength(before)
      await act(async () => { await vi.advanceTimersByTimeAsync(1) })
      expect(MockEventSource.instances).toHaveLength(before + 1)
    }
    // Final failure disables SSE for the session: no reconnect even after 60s,
    // REST polling keeps ticking and the UI no longer claims a live stream.
    const last = MockEventSource.instances[MockEventSource.instances.length - 1]
    act(() => { last.fail() })
    const countAfterDisable = MockEventSource.instances.length
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(MockEventSource.instances).toHaveLength(countAfterDisable)
    expect(screen.getByTestId('sseActive').textContent).toBe('false')
    expect(vi.mocked(api.poll).mock.calls.length).toBeGreaterThan(1)
    expect(Number(screen.getByTestId('spark').textContent)).toBeGreaterThan(0)
  })

  it('notifies exactly once per terminal run even if the status repeats', () => {
    withProvider(<RunPollingHarness />)
    fireEvent.click(screen.getByText('set-run-7'))
    const es = MockEventSource.instances[0]
    const terminal = makePoll({
      run_progress: { ...makePoll().run_progress, status_md: 'COMPLETED — 10/10', accuracy: '80%' },
    })
    act(() => { es.emit(terminal) })
    act(() => { es.emit(terminal) })
    const finishedCalls = toastMock.mock.calls.filter(c => String(c[0]?.title).includes('finished'))
    expect(finishedCalls).toHaveLength(1)
  })

  it('does not notify for non-terminal statuses', () => {
    withProvider(<RunPollingHarness />)
    fireEvent.click(screen.getByText('set-run-7'))
    const es = MockEventSource.instances[0]
    act(() => { es.emit(makePoll({ run_progress: { ...makePoll().run_progress, status_md: 'RUNNING 1/10' } })) })
    expect(toastMock).not.toHaveBeenCalled()
  })

  it('adopts an externally-started RUNNING run when idle', () => {
    withProvider(<RunPollingHarness />)
    const es = MockEventSource.instances[0]
    expect(screen.getByTestId('activeRunId').textContent).toBe('null')
    act(() => {
      es.emit(makePoll({
        active_runs: [
          { run_id: 42, model_name: 'm', benchmark_name: 'b', status: 'RUNNING', batch_id: 'batch-xyz', current_index: 1, total_samples: 10 },
        ],
      }))
    })
    expect(screen.getByTestId('activeRunId').textContent).toBe('42')
    expect(screen.getByTestId('activeBatchId').textContent).toBe('batch-xyz')
  })

  it('does not adopt external runs while the user tracks their own run', () => {
    withProvider(<RunPollingHarness />)
    fireEvent.click(screen.getByText('set-run-7'))
    const es = MockEventSource.instances[0]
    act(() => {
      es.emit(makePoll({
        active_runs: [
          { run_id: 42, model_name: 'm', benchmark_name: 'b', status: 'RUNNING', batch_id: null, current_index: 1, total_samples: 10 },
        ],
        run_progress: { ...makePoll().run_progress, status_md: 'RUNNING 1/10' },
      }))
    })
    expect(screen.getByTestId('activeRunId').textContent).toBe('7')
  })

  it('does not replace an explicitly selected run with a different RUNNING run', () => {
    withProvider(<RunPollingHarness />)
    fireEvent.click(screen.getByText('set-run-7'))
    const es = MockEventSource.instances[0]
    act(() => {
      es.emit(makePoll({
        active_runs: [
          { run_id: 42, model_name: 'm', benchmark_name: 'b', status: 'RUNNING', batch_id: null, current_index: 1, total_samples: 10 },
        ],
      }))
    })
    expect(screen.getByTestId('activeRunId').textContent).toBe('7')
  })

  it('keeps a queued selected run when the server reports idle progress', () => {
    withProvider(<RunPollingHarness />)
    fireEvent.click(screen.getByText('set-run-7'))
    const es = MockEventSource.instances[0]
    act(() => {
      es.emit(makePoll({
        active_runs: [],
        resume_queue: [
          { run_id: 7, model_name: 'm', benchmark_name: 'b', batch_id: '', position: 1 },
        ],
      }))
    })
    expect(screen.getByTestId('activeRunId').textContent).toBe('7')
  })

  it('does not terminal-clear a queued selected run', () => {
    withProvider(<RunPollingHarness />)
    fireEvent.click(screen.getByText('set-run-7'))
    const es = MockEventSource.instances[0]
    act(() => {
      es.emit(makePoll({
        run_progress: { ...makePoll().run_progress, status_md: 'COMPLETED — 10/10' },
        active_runs: [],
        resume_queue: [
          { run_id: 7, model_name: 'm', benchmark_name: 'b', batch_id: '', position: 1 },
        ],
      }))
    })
    expect(screen.getByTestId('activeRunId').textContent).toBe('7')
  })

  it('clears the active run and bumps historyRefreshKey when the server goes idle after a terminal status', () => {
    withProvider(<RunPollingHarness />)
    fireEvent.click(screen.getByText('set-run-7'))
    const es = MockEventSource.instances[0]
    act(() => {
      es.emit(makePoll({
        run_progress: { ...makePoll().run_progress, status_md: 'COMPLETED — 10/10', accuracy: '90%' },
        active_runs: [],
      }))
    })
    expect(screen.getByTestId('activeRunId').textContent).toBe('null')
    expect(Number(screen.getByTestId('refresh').textContent)).toBeGreaterThanOrEqual(1)
  })

  it('history resume keeps its explicit id over the first RUNNING run while queued', () => {
    withProvider(<RunPollingHarness />)
    // Mirrors HistoryResultsTab's SET_ACTIVE_RUN_ID after a successful resume.
    fireEvent.click(screen.getByText('set-run-7'))
    const es = MockEventSource.instances[0]
    const queuedRun = { run_id: 7, model_name: 'm', benchmark_name: 'b', batch_id: '', position: 1 }
    const pending = { ...makePoll().run_progress, status: 'PENDING', status_md: 'HumanEval — PENDING (0/164)' }
    act(() => {
      es.emit(makePoll({
        active_runs: [
          { run_id: 42, model_name: 'm', benchmark_name: 'b', status: 'RUNNING', batch_id: null, current_index: 3, total_samples: 10 },
        ],
        resume_queue: [queuedRun],
        run_progress: pending,
      }))
    })
    expect(screen.getByTestId('activeRunId').textContent).toBe('7')
    // A SSE stream may still be bound to the old run while the queued one
    // waits: a gap with no active runs must not drop the explicit selection.
    act(() => {
      es.emit(makePoll({ active_runs: [], resume_queue: [queuedRun], run_progress: pending }))
    })
    expect(screen.getByTestId('activeRunId').textContent).toBe('7')
  })

  it('does not clear the selected run on a terminal poll belonging to another run', () => {
    withProvider(<RunPollingHarness />)
    fireEvent.click(screen.getByText('set-run-7'))
    const es = MockEventSource.instances[0]
    const otherRunTerminal = makePoll({
      // The server redirected run_progress to run #99 (batch hand-off), so its
      // COMPLETED status says nothing about the user-selected run #7.
      active_run_override: 99,
      run_progress: { ...makePoll().run_progress, status: 'COMPLETED', status_md: 'AIME — COMPLETED (5/5)', accuracy: '80%' },
      active_runs: [],
    })
    act(() => { es.emit(otherRunTerminal) })
    expect(screen.getByTestId('activeRunId').textContent).toBe('7')
    const finished = toastMock.mock.calls.filter(c => String(c[0]?.title).includes('finished'))
    expect(finished).toHaveLength(1)
    expect(finished[0][0].title).toContain('Run #99')
    act(() => { es.emit(otherRunTerminal) })
    expect(toastMock.mock.calls.filter(c => String(c[0]?.title).includes('finished'))).toHaveLength(1)
  })

  it('feeds hardware history from the SSE tick and stops the duplicate HTTP poller', async () => {
    vi.useFakeTimers()
    withProvider(<BothPollingHarness />)
    // One bootstrap HTTP tick before the stream's first message.
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByTestId('sseActive').textContent).toBe('false')
    const es = MockEventSource.instances[0]
    act(() => { es.emit(makePoll()) })
    expect(screen.getByTestId('sseActive').textContent).toBe('true')
    expect(screen.getByTestId('hwLen').textContent).toBe('2')
    const callsAfterConnect = vi.mocked(api.getTelemetry).mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(12000) })
    expect(vi.mocked(api.getTelemetry).mock.calls.length).toBe(callsAfterConnect)
    expect(screen.getByTestId('hwLen').textContent).toBe('2')
    act(() => { es.emit(makePoll()) })
    expect(screen.getByTestId('hwLen').textContent).toBe('3')
  })

  it('still updates spark data through the REST poll fallback', async () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', undefined)
    vi.mocked(api.poll).mockResolvedValue(makePoll() as never)
    withProvider(<RunPollingHarness />)
    await act(async () => { await vi.advanceTimersByTimeAsync(3100) })
    expect(api.poll).toHaveBeenCalled()
    expect(screen.getByTestId('spark').textContent).toBe('1')
  })

  it('keeps one SSE stream and no REST poll while the stream is healthy', async () => {
    vi.useFakeTimers()
    vi.mocked(api.poll).mockResolvedValue(makePoll() as never)
    withProvider(<RunPollingHarness />)
    act(() => { MockEventSource.instances[0].emit(makePoll()) })
    const callsAfterConnect = vi.mocked(api.poll).mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    // Observable final state: the healthy stream is not torn down or polled
    // alongside a hidden 1s reconnect tick, even after many seconds idle.
    expect(MockEventSource.instances).toHaveLength(1)
    expect(MockEventSource.instances[0].closed).toBe(false)
    expect(vi.mocked(api.poll).mock.calls.length).toBe(callsAfterConnect)
    expect(screen.getByTestId('sseActive').textContent).toBe('true')
  })

  it('reconnects exactly at the 1s boundary after a single SSE error', async () => {
    vi.useFakeTimers()
    vi.mocked(api.poll).mockResolvedValue(makePoll() as never)
    withProvider(<RunPollingHarness />)
    act(() => { MockEventSource.instances[0].fail() })
    await act(async () => { await vi.advanceTimersByTimeAsync(999) })
    expect(MockEventSource.instances).toHaveLength(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(MockEventSource.instances).toHaveLength(2)
    expect(MockEventSource.instances[1].url).toContain('/poll/stream')
  })

  it('caps terminal-notification dedupe keys to a bounded set', () => {
    withProvider(<RunPollingHarness />)
    const es = MockEventSource.instances[0]
    const terminal = (id: number) => makePoll({
      active_run_override: id,
      run_progress: { ...makePoll().run_progress, status: 'COMPLETED', status_md: `Run ${id} — COMPLETED` },
      active_runs: [],
    })
    for (let i = 0; i < 210; i++) act(() => { es.emit(terminal(i)) })
    const finished = () => toastMock.mock.calls.filter(c => String(c[0]?.title).includes('finished')).length
    expect(finished()).toBe(210)
    act(() => { es.emit(terminal(209)) })
    expect(finished()).toBe(210)
    // The oldest key was evicted at the cap — it is no longer remembered.
    act(() => { es.emit(terminal(0)) })
    expect(finished()).toBe(211)
  })
})

describe('useHealthPolling', () => {
  function HealthHarness() {
    useHealthPolling()
    return <Probe />
  }

  it('sets serverOnline true when health succeeds', async () => {
    withProvider(<HealthHarness />)
    await waitFor(() => expect(screen.getByTestId('serverOnline').textContent).toBe('true'))
  })

  it('sets serverOnline false when health fails', async () => {
    vi.mocked(api.health).mockRejectedValue(new Error('down') as never)
    withProvider(<HealthHarness />)
    await waitFor(() => expect(screen.getByTestId('serverOnline').textContent).toBe('false'))
  })

  it('re-polls on the configured interval', async () => {
    vi.useFakeTimers()
    withProvider(<HealthHarness />)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const callsAfterMount = vi.mocked(api.health).mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(30000) })
    expect(vi.mocked(api.health).mock.calls.length).toBeGreaterThan(callsAfterMount)
  })
})

describe('useHardwarePolling', () => {
  function HardwareHarness() {
    useHardwarePolling()
    return <Probe />
  }

  it('appends a hardware tick from telemetry', async () => {
    withProvider(<HardwareHarness />)
    await waitFor(() => expect(screen.getByTestId('hwLen').textContent).toBe('1'))
    expect(screen.getByTestId('hwTick').textContent).toBe('1')
  })

  it('does not poll while telemetry is paused', async () => {
    withProvider(<HardwareHarness />)
    await waitFor(() => expect(vi.mocked(api.getTelemetry)).toHaveBeenCalled())
    vi.mocked(api.getTelemetry).mockClear()
    fireEvent.click(screen.getByText('pause-telemetry'))
    await act(async () => { await new Promise(r => setTimeout(r, 20)) })
    expect(vi.mocked(api.getTelemetry)).not.toHaveBeenCalled()
  })

  it('warns (not throws) when telemetry fails', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.mocked(api.getTelemetry).mockRejectedValueOnce(new Error('boom') as never)
    withProvider(<HardwareHarness />)
    await waitFor(() => expect(warn).toHaveBeenCalled())
    expect(screen.getByTestId('hwLen').textContent).toBe('0')
    warn.mockRestore()
  })

  it('stands down when the SSE stream takes over telemetry', async () => {
    vi.useFakeTimers()
    withProvider(<HardwareHarness />)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByTestId('hwLen').textContent).toBe('1')
    fireEvent.click(screen.getByText('sse-on'))
    vi.mocked(api.getTelemetry).mockClear()
    await act(async () => { await vi.advanceTimersByTimeAsync(12000) })
    expect(vi.mocked(api.getTelemetry)).not.toHaveBeenCalled()
    expect(screen.getByTestId('hwLen').textContent).toBe('1')
  })
})

describe('useTitleSync', () => {
  function TitleHarness({ statusMd, progress }: { statusMd: string; progress: number }) {
    useTitleSync()
    const { dispatch } = useApp()
    return (
      <button
        data-testid="seed"
        onClick={() => {
          dispatch({ type: 'SET_ACTIVE_RUN_ID', payload: 7 })
          dispatch({
            type: 'SET_RUN_STATUS',
            payload: makePoll({ run_progress: { ...makePoll().run_progress, status_md: statusMd, progress, active_task: 'MMLU-Pro' } }),
          })
        }}
      >seed</button>
    )
  }

  it('sets a [pct%] title while running and resets to BenchMax otherwise', async () => {
    withProvider(<TitleHarness statusMd="RUNNING 4/10" progress={0.42} />)
    fireEvent.click(screen.getByTestId('seed'))
    await waitFor(() => expect(document.title).toBe('[42%] MMLU-Pro — BenchMax'))
  })

  it('resets the title to BenchMax when idle', async () => {
    withProvider(<TitleHarness statusMd="" progress={0} />)
    expect(document.title).toBe('BenchMax')
  })
})

describe('useSettingsSync', () => {
  function SettingsHarness() {
    useSettingsSync()
    return <Probe />
  }

  it('persists settings changes to localStorage', async () => {
    withProvider(<SettingsHarness />)
    fireEvent.click(screen.getByText('set-poll-5000'))
    await waitFor(() => {
      const raw = localStorage.getItem('benchmax-settings') || ''
      expect(raw).toContain('"runPollMs":5000')
    })
  })
})
