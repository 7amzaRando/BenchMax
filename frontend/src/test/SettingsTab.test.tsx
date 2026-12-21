import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import SettingsTab from '@/pages/SettingsTab'
import { BenchMaxProvider } from '@/lib/context'
import { useSettingsSync, useThemeSync } from '@/lib/hooks'

vi.mock('@/lib/api', () => ({
  authStatus: vi.fn(() => Promise.resolve({ password_set: false })),
  authSetup: vi.fn(() => Promise.resolve({ status: 'ok' })),
  getHfToken: vi.fn(() => Promise.resolve({ token: '', set: false })),
  setHfToken: vi.fn(() => Promise.resolve({ status: 'saved' })),
  getJudgeConfig: vi.fn(() => Promise.resolve({ api_url: '', model: '', enabled: true, api_key_set: false, api_key: '' })),
  setJudgeConfig: vi.fn(() => Promise.resolve({ api_url: '', model: '', enabled: true, api_key_set: false, api_key: '' })),
  downloadAuthorized: vi.fn(() => Promise.resolve()),
  getMcpInfo: vi.fn(() => Promise.resolve({
    mounted: true, endpoint: '/mcp', tools: ['list_benchmarks', 'run_benchmark'],
    stdio_command: ['py', 'mcp_server.py'], install_command: 'py cli.py install-mcp --client all',
  })),
  installMcp: vi.fn(() => Promise.resolve({ status: 'ok', action: 'written to', configs: { claude: 'c.json' } })),
  listCustomBenchmarks: vi.fn(() => Promise.resolve({ benchmarks: [] })),
  getCustomBenchmark: vi.fn(() => Promise.resolve({ schema_version: 1, name: '', slug: '', samples: [] })),
  createCustomBenchmark: vi.fn(() => Promise.resolve({ status: 'created' })),
  updateCustomBenchmark: vi.fn(() => Promise.resolve({ status: 'updated' })),
  deleteCustomBenchmark: vi.fn(() => Promise.resolve({ status: 'deleted' })),
  validateCustomBenchmark: vi.fn(() => Promise.resolve({ ok: true, errors: [], samples: 0 })),
  invalidateBenchmarksCache: vi.fn(),
  getStorageLocations: vi.fn(() => Promise.resolve({
    mode: 'source',
    app_path: 'C:\\BenchMax',
    config_root: 'C:\\BenchMax',
    dataset_dirs: ['C:\\BenchMax\\data'],
    locations: [
      { key: 'datasets', label: 'Datasets (full / installed)', path: 'C:\\BenchMax\\data', exists: true, kind: 'dir', note: 'Downloaded full datasets belong here.', file_count: 40 },
      { key: 'benchmarks', label: 'Built-in benchmarks', path: 'C:\\BenchMax\\backend\\benchmarks', exists: true, kind: 'dir', note: '', file_count: null },
      { key: 'database', label: 'Results database', path: 'C:\\BenchMax\\records\\benchmax.db', exists: true, kind: 'file', note: '', file_count: null },
    ],
  })),
  openStorageFolder: vi.fn(() => Promise.resolve({ status: 'ok', path: 'C:\\BenchMax\\data' })),
}))

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast: vi.fn() }),
  ToastProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

// Mount the same persistence hooks AppContent uses — settings/theme only
// reach localStorage through them.
function renderSettings() {
  function Boot() {
    useSettingsSync()
    useThemeSync()
    return <SettingsTab />
  }
  return render(<BenchMaxProvider><Boot /></BenchMaxProvider>)
}

describe('SettingsTab', () => {
  beforeEach(() => { localStorage.clear() })

  it('renders all sections', () => {
    renderSettings()
    // The sticky sub-nav repeats the section headings, so assert presence, not uniqueness.
    for (const t of ['Run defaults', 'Connection resilience', 'Live updates', 'Appearance', 'Access & secrets', 'Data', 'About']) {
      expect(screen.getAllByText(t).length).toBeGreaterThan(0)
    }
  })

  it('shows the Custom benchmarks section with warning and empty state', async () => {
    const api = await import('@/lib/api')
    renderSettings()
    expect(screen.getAllByText('Custom benchmarks').length).toBeGreaterThan(0)
    expect(screen.getByText(/Custom benchmarks run locally and use the built-in scorers/)).toBeInTheDocument()
    await waitFor(() => {
      expect(api.listCustomBenchmarks).toHaveBeenCalled()
      expect(screen.getByText(/No custom benchmarks yet/)).toBeInTheDocument()
    })
  })

  it('lists a saved custom benchmark and opens the editor prefilled', async () => {
    const api = await import('@/lib/api')
    vi.mocked(api.listCustomBenchmarks).mockResolvedValueOnce({
      benchmarks: [{ name: 'My Company Eval', slug: 'my-company-eval', samples: 12, category: 'Custom', updated_at: '2026-11-13T10:00:00Z' }],
    })
    vi.mocked(api.getCustomBenchmark).mockResolvedValueOnce({
      schema_version: 1, name: 'My Company Eval', slug: 'my-company-eval',
      description: 'internal product questions', category: 'Custom', samples: [],
    })
    renderSettings()
    expect(await screen.findByText('My Company Eval')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
    const jsonBox = await screen.findByLabelText('Custom benchmark JSON definition') as HTMLTextAreaElement
    expect(JSON.parse(jsonBox.value).slug).toBe('my-company-eval')
    expect(screen.getByLabelText('Custom benchmark name')).toBeInTheDocument()
  })

  it('shows MCP status and copyable endpoint once info loads', async () => {
    renderSettings()
    expect((await screen.findAllByText('AI access (MCP)')).length).toBeGreaterThan(0)
    await waitFor(() => {
      expect(screen.getByText(/Live — 2 tools/)).toBeInTheDocument()
    })
    // Manual config lives behind a disclosure until asked for.
    fireEvent.click(screen.getByText(/Manual setup/))
    expect(await screen.findByLabelText('MCP endpoint URL')).toBeInTheDocument()
  })

  it('one-click install calls the endpoint and confirms', async () => {
    const api = await import('@/lib/api')
    renderSettings()
    fireEvent.click(await screen.findByText('Connect all my apps'))
    await waitFor(() => {
      expect(api.installMcp).toHaveBeenCalledWith({ clients: ['all'], url: window.location.origin })
      expect(screen.getByText(/Connected claude/)).toBeInTheDocument()
    })
  })

  it('shows resolved storage paths on demand and can open a folder', async () => {
    const api = await import('@/lib/api')
    renderSettings()
    fireEvent.click(screen.getByRole('button', { name: 'Show storage locations' }))
    await waitFor(() => expect(api.getStorageLocations).toHaveBeenCalled())
    expect((await screen.findAllByText('C:\\BenchMax\\data')).length).toBeGreaterThan(0)
    expect(screen.getByText('Source checkout')).toBeInTheDocument()
    expect(screen.getByText(/40 JSON files/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Open Datasets (full / installed) folder' }))
    await waitFor(() => expect(api.openStorageFolder).toHaveBeenCalledWith('datasets'))
  })

  it('keeps Tab focus inside the custom-benchmark dialog', async () => {
    renderSettings()
    fireEvent.click(screen.getByRole('button', { name: 'New benchmark' }))
    const dialog = screen.getByRole('dialog', { name: /New custom benchmark/ })
    const focusable = Array.from(dialog.querySelectorAll<HTMLElement>('button, [href], input, textarea, select, [tabindex]:not([tabindex="-1"])'))
      .filter(el => !el.hasAttribute('disabled') && el.tabIndex !== -1)
    expect(focusable.length).toBeGreaterThan(2)
    const first = focusable[0]
    const last = focusable[focusable.length - 1]
    last.focus()
    fireEvent.keyDown(last, { key: 'Tab' })
    expect(document.activeElement).toBe(first)
    first.focus()
    fireEvent.keyDown(first, { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(last)
  })

  it('invalidates the benchmark cache after saving a custom benchmark', async () => {
    const api = await import('@/lib/api')
    vi.mocked(api.invalidateBenchmarksCache).mockClear()
    renderSettings()
    fireEvent.click(screen.getByRole('button', { name: 'New benchmark' }))
    fireEvent.change(screen.getByLabelText('Custom benchmark name'), { target: { value: 'Company eval' } })
    const dialog = screen.getByRole('dialog', { name: /New custom benchmark/ })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(vi.mocked(api.createCustomBenchmark)).toHaveBeenCalled())
    expect(vi.mocked(api.invalidateBenchmarksCache)).toHaveBeenCalled()
  })

  it('persists a changed default to localStorage', async () => {
    renderSettings()
    const maxTokens = screen.getByLabelText('Default max tokens') as HTMLInputElement
    fireEvent.change(maxTokens, { target: { value: '4096' } })
    await waitFor(() => {
      const raw = localStorage.getItem('benchmax-settings')
      expect(raw).toContain('4096')
    })
  })

  it('switches themes and resets all settings', async () => {
    renderSettings()
    fireEvent.click(screen.getByRole('button', { name: /Classic/ }))
    await waitFor(() => {
      expect(localStorage.getItem('benchmax-theme')).toBe('classic')
      expect(document.documentElement.dataset.theme).toBe('classic')
      expect(document.documentElement.classList.contains('dark')).toBe(false)
    })
    fireEvent.click(screen.getByRole('button', { name: /Walnut/ }))
    await waitFor(() => {
      expect(localStorage.getItem('benchmax-theme')).toBe('walnut')
      expect(document.documentElement.dataset.theme).toBe('walnut')
      expect(document.documentElement.classList.contains('dark')).toBe(true)
    })
    fireEvent.click(screen.getByRole('button', { name: /Obsidian/ }))
    await waitFor(() => {
      expect(document.documentElement.dataset.theme).toBe('obsidian')
      expect(document.documentElement.classList.contains('dark')).toBe(true)
    })
    fireEvent.click(screen.getByText('Reset all settings'))
    await waitFor(() => {
      const raw = localStorage.getItem('benchmax-settings')
      expect(raw).toContain('8192')
    })
  })

  it('persists stream timeout and retries', async () => {
    renderSettings()
    const timeout = screen.getByLabelText('Default stream timeout') as HTMLInputElement
    fireEvent.change(timeout, { target: { value: '120' } })
    const retries = screen.getByLabelText('Default stream retries') as HTMLInputElement
    fireEvent.change(retries, { target: { value: '3' } })
    await waitFor(() => {
      const raw = localStorage.getItem('benchmax-settings') || ''
      expect(raw).toContain('"streamTimeout":120')
      expect(raw).toContain('"streamRetries":3')
    })
  })

  it('saves provider default and telemetry-paused default', async () => {
    renderSettings()
    const url = screen.getByLabelText('Default provider URL') as HTMLInputElement
    fireEvent.change(url, { target: { value: 'http://mybox:11434/v1' } })
    const boxes = screen.getAllByRole('checkbox')
    const pauseBox = boxes.find(b => b.parentElement?.textContent?.includes('Pause hardware telemetry')) as HTMLInputElement
    fireEvent.click(pauseBox)
    await waitFor(() => {
      const raw = localStorage.getItem('benchmax-settings') || ''
      expect(raw).toContain('mybox:11434')
      expect(raw).toContain('telemetryPausedByDefault')
    })
  })
})
