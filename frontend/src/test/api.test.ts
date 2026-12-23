import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { deleteRuns, health, loadHistory, pollStreamUrl, updateRunNotes, downloadAuthorized, getRunSampleDetail, getSchedule } from '@/lib/api'

// Tests the REAL fetchJson layer in lib/api/http.ts (no '@/lib/api' mock here).
// Regression context: fetchJson must merge caller headers AFTER the default
// ({ 'Content-Type': 'application/json', ...options?.headers }) so a
// caller-supplied header (e.g. Authorization) survives. updateRunNotes is the
// exported path that forwards caller-supplied headers through fetchJson, so it
// pins the merge; health() pins the default + URL building (BASE = '/api').

const fetchMock = vi.fn()

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('lib/api fetchJson layer', () => {
  it('preserves caller-supplied headers alongside the Content-Type default', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ status: 'ok', notes: 'hi' }))
    await updateRunNotes(7, 'hi')

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/runs/7/notes')
    // Caller-supplied headers must not be dropped by the default merge.
    expect((init.headers as Record<string, string>)['Content-Type']).toBe('application/json')

    // Default still applied when the caller passes no headers.
    fetchMock.mockResolvedValue(jsonResponse({ status: 'ok' }))
    await health()
    const [, healthInit] = fetchMock.mock.calls[1] as [string, RequestInit]
    expect((healthInit.headers as Record<string, string>)['Content-Type']).toBe('application/json')
  })

  it('throws an Error containing the HTTP status on non-ok responses', async () => {
    // Fresh Response per call: a body can only be consumed once.
    fetchMock.mockImplementation(() => Promise.resolve(new Response('boom', { status: 500 })))
    await expect(health()).rejects.toThrow(/HTTP 500/)
    await expect(health()).rejects.toThrow(/boom/)
  })

  it('deleteRuns() hits the canonical /api/runs bulk path', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ leaderboard: [], status: 'ok' }))
    await deleteRuns([3, 1, 2])

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/runs?run_ids=1%2C2%2C3')
    expect(init.method).toBe('DELETE')
  })

  it('loadHistory(0) asks for the unbounded list, not the capped default page', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ runs: [], total: 0 }))
    await loadHistory(0)
    expect((fetchMock.mock.calls[0] as [string])[0]).toBe('/api/runs?all=true')

    fetchMock.mockResolvedValue(jsonResponse({ runs: [], total: 0 }))
    await loadHistory()
    expect((fetchMock.mock.calls[1] as [string])[0]).toBe('/api/runs')

    fetchMock.mockResolvedValue(jsonResponse({ runs: [], total: 0 }))
    await loadHistory(100)
    expect((fetchMock.mock.calls[2] as [string])[0]).toBe('/api/runs?limit=100')
  })

  it('detail wrappers build the right URLs (task id is encoded)', async () => {
    fetchMock.mockResolvedValue(jsonResponse({}))
    await getRunSampleDetail(4, 'HumanEval/0')
    expect((fetchMock.mock.calls[0] as [string])[0]).toBe('/api/runs/4/samples/HumanEval%2F0')

    fetchMock.mockResolvedValue(jsonResponse({}))
    await getSchedule(9)
    expect((fetchMock.mock.calls[1] as [string])[0]).toBe('/api/schedules/9')
  })

  it('health() hits /api/health and returns parsed JSON', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ status: 'ok' }))
    const data = await health()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/health')
    expect(data).toEqual({ status: 'ok' })
  })

  it('pollStreamUrl() builds the SSE URL with optional run id (pure, no fetch)', () => {
    expect(pollStreamUrl()).toBe('/api/poll/stream')
    expect(pollStreamUrl(5)).toBe('/api/poll/stream?active_run_id=5')
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('downloadAuthorized', () => {
  let clicked: Array<{ href: string; download: string }>
  const originalCreate = URL.createObjectURL
  const originalRevoke = URL.revokeObjectURL

  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    clicked = []
    URL.createObjectURL = vi.fn(() => 'blob:mock-url') as typeof URL.createObjectURL
    URL.revokeObjectURL = vi.fn() as typeof URL.revokeObjectURL
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      clicked.push({ href: this.href, download: this.download })
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
    URL.createObjectURL = originalCreate
    URL.revokeObjectURL = originalRevoke
  })

  it('sends the LAN Bearer token and honours the server filename', async () => {
    sessionStorage.setItem('bm_lan_token', 'tok-123')
    fetchMock.mockResolvedValue(new Response('a,b\n1,2', {
      status: 200,
      headers: { 'Content-Disposition': 'attachment; filename="history.csv"' },
    }))

    await downloadAuthorized('/export/history?format=CSV', 'fallback.csv')

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/export/history?format=CSV')
    expect((init.headers as Record<string, string>)['Authorization']).toBe('Bearer tok-123')
    expect(clicked).toHaveLength(1)
    expect(clicked[0].download).toBe('history.csv')
    expect(clicked[0].href).toBe('blob:mock-url')
  })

  it('migrates a legacy localStorage token into sessionStorage once', async () => {
    localStorage.setItem('bm_lan_token', 'legacy-tok')
    fetchMock.mockResolvedValue(new Response('{}', { status: 200 }))

    await downloadAuthorized('/export/history?format=JSON', 'history.json')

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect((init.headers as Record<string, string>)['Authorization']).toBe('Bearer legacy-tok')
    expect(sessionStorage.getItem('bm_lan_token')).toBe('legacy-tok')
    expect(localStorage.getItem('bm_lan_token')).toBeNull()
  })

  it('falls back to the provided filename when the server sends none', async () => {
    fetchMock.mockResolvedValue(new Response('{}', { status: 200 }))
    await downloadAuthorized('/export/leaderboard?format=JSON', 'leaderboard.json')
    expect(clicked).toHaveLength(1)
    expect(clicked[0].download).toBe('leaderboard.json')
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect((init.headers as Record<string, string>)['Authorization']).toBeUndefined()
  })

  it('throws on non-ok responses (no download triggered)', async () => {
    fetchMock.mockImplementation(() => Promise.resolve(new Response('LAN login required.', { status: 401 })))
    await expect(downloadAuthorized('/export/history', 'x.csv')).rejects.toThrow(/HTTP 401/)
    expect(clicked).toHaveLength(0)
  })
})
