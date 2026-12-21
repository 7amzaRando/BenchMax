import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import SettingsTab from '@/pages/SettingsTab'
import { BenchMaxProvider } from '@/lib/context'
import { useSettingsSync, useThemeSync } from '@/lib/hooks'

const toastMock = vi.fn()

vi.mock('@/lib/api', () => ({
  authStatus: vi.fn(() => Promise.resolve({ password_set: false })),
  authSetup: vi.fn(() => Promise.resolve({ status: 'ok' })),
  getHfToken: vi.fn(() => Promise.resolve({ token: '', set: false })),
  setHfToken: vi.fn(() => Promise.resolve({ status: 'saved' })),
  getJudgeConfig: vi.fn(() => Promise.resolve({ api_url: '', model: '', enabled: true, api_key_set: false, api_key: '' })),
  setJudgeConfig: vi.fn(() => Promise.resolve({ api_url: '', model: '', enabled: true, api_key_set: false, api_key: '' })),
  downloadAuthorized: vi.fn(() => Promise.resolve()),
  getMcpInfo: vi.fn(() => Promise.resolve({
    mounted: true, endpoint: '/mcp', tools: [],
    stdio_command: ['py', 'mcp_server.py'], install_command: 'py cli.py install-mcp',
  })),
  installMcp: vi.fn(() => Promise.resolve({ status: 'ok' })),
  listCustomBenchmarks: vi.fn(() => Promise.resolve({ benchmarks: [] })),
  getCustomBenchmark: vi.fn(() => Promise.resolve({ schema_version: 1, name: '', slug: '', samples: [] })),
  createCustomBenchmark: vi.fn(() => Promise.resolve({ status: 'created' })),
  updateCustomBenchmark: vi.fn(() => Promise.resolve({ status: 'updated' })),
  deleteCustomBenchmark: vi.fn(() => Promise.resolve({ status: 'deleted' })),
  validateCustomBenchmark: vi.fn(() => Promise.resolve({ ok: true, errors: [], samples: 0 })),
  invalidateBenchmarksCache: vi.fn(),
}))

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast: toastMock }),
  ToastProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

function renderSettings() {
  function Boot() {
    useSettingsSync()
    useThemeSync()
    return <SettingsTab />
  }
  return render(<BenchMaxProvider><Boot /></BenchMaxProvider>)
}

function importFile(contents: string, name = 'benchmax-settings.json') {
  const input = screen.getByLabelText('Import settings file') as HTMLInputElement
  const file = new File([contents], name, { type: 'application/json' })
  fireEvent.change(input, { target: { files: [file] } })
}

describe('Settings import with a garbage-filled file', () => {
  beforeEach(() => {
    localStorage.clear()
    toastMock.mockClear()
  })

  it('clamps out-of-range values, drops wrong types and unknown keys', async () => {
    renderSettings()
    importFile(JSON.stringify({
      runPollMs: 'abc',          // wrong type → dropped, default kept
      hardwarePollMs: 999999,    // clamped to 30000
      temperature: 99,           // top-level unknown key → dropped entirely
      bogusKey: 'nope',          // unknown → dropped
      runDefaults: {
        temperature: 99,         // clamped to 2
        maxTokens: 4096,         // valid → kept
        streamRetries: 'lots',   // wrong type → default kept
        evilInjection: '<script>',
      },
    }))
    await waitFor(() => {
      const raw = localStorage.getItem('benchmax-settings') || ''
      expect(raw).toContain('"hardwarePollMs":30000')
      expect(raw).toContain('"temperature":2')
      expect(raw).toContain('"maxTokens":4096')
    })
    const stored = JSON.parse(localStorage.getItem('benchmax-settings')!)
    expect(stored.runPollMs).toBe(3000)               // 'abc' rejected → default
    expect(stored.runDefaults.streamRetries).toBe(1)  // default kept
    expect(stored).not.toHaveProperty('bogusKey')
    expect(stored).not.toHaveProperty('temperature')  // top-level key dropped
    expect(stored.runDefaults).not.toHaveProperty('evilInjection')
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ variant: 'success', title: 'Settings imported' }))
  })

  it('refuses a file with no valid BenchMax keys and leaves settings untouched', async () => {
    renderSettings()
    const before = localStorage.getItem('benchmax-settings')
    importFile(JSON.stringify({ totally: 'unrelated', nope: 123 }))
    await waitFor(() => {
      expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ variant: 'error', title: 'Import failed' }))
    })
    expect(localStorage.getItem('benchmax-settings')).toBe(before)
  })

  it('refuses non-JSON garbage', async () => {
    renderSettings()
    importFile('this is {{{ not json')
    await waitFor(() => {
      expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ variant: 'error', title: 'Import failed' }))
    })
  })

  it('refuses a JSON array at the top level', async () => {
    renderSettings()
    importFile(JSON.stringify([{ runPollMs: 5000 }]))
    await waitFor(() => {
      expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({ variant: 'error', title: 'Import failed' }))
    })
  })
})
