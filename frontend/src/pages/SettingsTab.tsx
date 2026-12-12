import { useEffect, useState, useRef } from 'react'
import { useApp, sanitizeSettingsPatch, type Action } from '@/lib/context'
import { THEMES } from '@/lib/themes'
import { APP_VERSION, BENCHMARK_COUNT } from '@/lib/version'
import * as api from '@/lib/api'
import { useToast } from '@/components/ui/toast-provider'
import { Hint } from '@/components/ui/hint'
import { CopyButton } from '@/components/ui/copy-button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import DataMaintenancePanel from '@/components/DataMaintenancePanel'

type SettingsPatch = Extract<Action, { type: 'SET_SETTINGS' }>['payload']

// — Custom benchmarks (user-authored JSON definitions) —

const CUSTOM_TEMPLATE = `{
  "schema_version": 1,
  "samples": [
    {
      "task_id": "q1",
      "prompt": "Which SQL clause filters rows?\\nA) WHERE\\nB) GROUP BY\\nC) ORDER BY\\nD) JOIN",
      "type": "mcq",
      "answer": "A",
      "valid_letters": ["A", "B", "C", "D"]
    }
  ]
}`

type CustomDlg = {
  mode: 'new' | 'edit'
  slug: string
  name: string
  description: string
  category: string
  json: string
  errors: string[]
  busy: boolean
}

function newCustomDlg(): CustomDlg {
  return { mode: 'new', slug: '', name: '', description: '', category: 'Custom', json: CUSTOM_TEMPLATE, errors: [], busy: false }
}

function buildCustomDoc(d: CustomDlg): Record<string, unknown> {
  if (!d.name.trim()) throw new Error('Name is required.')
  let parsed: unknown
  try {
    parsed = JSON.parse(d.json)
  } catch (e) {
    throw new Error(`JSON is not valid: ${e instanceof Error ? e.message : String(e)}`)
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('JSON must be an object.')
  return { ...(parsed as Record<string, unknown>), name: d.name.trim(), description: d.description, category: d.category }
}

// The server returns 400 with {"detail": {"errors": [...]}} — fetchJson wraps
// it in an Error whose message holds the raw JSON text, so unwrap it here.
function parseValidationErrors(e: unknown): string[] {
  const msg = e instanceof Error ? e.message : String(e)
  const idx = msg.indexOf('{')
  if (idx >= 0) {
    try {
      const parsed = JSON.parse(msg.slice(idx)) as { detail?: { errors?: unknown } }
      const errors = parsed?.detail?.errors
      if (Array.isArray(errors) && errors.length) return errors.map(String)
    } catch { /* fall through to the raw message */ }
  }
  return [msg]
}

function Section({ id, title, desc, hint, wide, children }: { id: string; title: string; desc: string; hint?: React.ReactNode; wide?: boolean; children: React.ReactNode }) {
  return (
    <section id={id} className={`scroll-mt-24 rounded-xl border border-border bg-card p-5 shadow-sm ${wide ? 'xl:col-span-2' : ''}`}>
      <h2 className="text-sm font-semibold tracking-tight">{title}{hint && <Hint text={hint} />}</h2>
      <p className="text-xs text-muted-foreground mt-0.5 mb-4">{desc}</p>
      <div className="space-y-4">{children}</div>
    </section>
  )
}

function Row({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="text-xs font-medium">{label}{hint && <Hint text={hint} />}</span>
      <div className="mt-1.5">{children}</div>
    </label>
  )
}

const inputCls = 'flex h-9 w-full rounded-lg border border-border bg-card px-3 text-sm focus:outline-none focus:ring-2 focus:ring-[var(--primary)]/40'

function mcpSnippet(mcp: api.McpInfo, client: string, origin: string): string {
  const [py, srv] = mcp.stdio_command
  const env = { BENCHMAX_URL: origin }
  if (client === 'opencode') {
    return JSON.stringify({ mcp: { benchmax: { type: 'local', command: [py, srv], environment: env, enabled: true } } }, null, 2)
  }
  if (client === 'vscode') {
    return JSON.stringify({ servers: { benchmax: { type: 'stdio', command: py, args: [srv], env } } }, null, 2)
  }
  return JSON.stringify({ mcpServers: { benchmax: { command: py, args: [srv], env } } }, null, 2)
}

// Webhook destinations often carry a secret token in the path — show only
// the origin so the list stays readable without leaking the full URL.
function maskWebhookUrl(url: string): string {
  try {
    const u = new URL(url)
    const suffix = u.pathname && u.pathname !== '/' ? '/…' : ''
    return `${u.protocol}//${u.host}${suffix}`
  } catch {
    const clean = url.split('?')[0]
    return clean.length > 16 ? `${clean.slice(0, 16)}…` : clean
  }
}

const SECTIONS: { id: string; label: string }[] = [
  { id: 'run-defaults', label: 'Run defaults' },
  { id: 'resilience', label: 'Connection resilience' },
  { id: 'live-updates', label: 'Live updates' },
  { id: 'appearance', label: 'Appearance' },
  { id: 'provider', label: 'Provider' },
  { id: 'access', label: 'Access & secrets' },
  { id: 'mcp', label: 'AI access (MCP)' },
  { id: 'webhooks', label: 'Webhooks' },
  { id: 'updates', label: 'Updates' },
  { id: 'data', label: 'Data' },
  { id: 'data-maintenance', label: 'Data maintenance' },
  { id: 'custom', label: 'Custom benchmarks' },
  { id: 'about', label: 'About' },
]

export default function SettingsTab() {
  const { state, dispatch } = useApp()
  const { toast } = useToast()
  const s = state.settings
  const rd = s.runDefaults
  const set = (p: SettingsPatch) => dispatch({ type: 'SET_SETTINGS', payload: p })

  // — Access & secrets (server-backed, local state) —
  const [lanSet, setLanSet] = useState<boolean | null>(null)
  const [lanEnabled, setLanEnabled] = useState<boolean | null>(null)
  const [newPw, setNewPw] = useState('')
  const [newPw2, setNewPw2] = useState('')
  const [hfToken, setHfToken] = useState('')
  const [hfSaved, setHfSaved] = useState(false)
  const [hfError, setHfError] = useState<string | null>(null)
  const [lbKey, setLbKey] = useState('')
  const [lbSaved, setLbSaved] = useState(false)
  const [mcp, setMcp] = useState<api.McpInfo | null>(null)
  const [mcpClient, setMcpClient] = useState('claude')
  const [mcpInstalled, setMcpInstalled] = useState<string | null>(null)
  // — Storage locations (resolved by the server for source vs .exe installs) —
  const [storage, setStorage] = useState<api.StorageLocations | null>(null)
  const [storageLoading, setStorageLoading] = useState(false)
  const [storageOpening, setStorageOpening] = useState<string | null>(null)
  // — Webhooks: event subscription registry. Loaded lazily on panel focus/click —
  // never on mount (SettingsTab renders inside a fully mocked API in tests).
  const [webhookEvents, setWebhookEvents] = useState<api.WebhookEventOption[]>([])
  const [webhooks, setWebhooks] = useState<api.WebhookEntry[]>([])
  const [webhooksLoaded, setWebhooksLoaded] = useState(false)
  const [webhooksLoading, setWebhooksLoading] = useState(false)
  const [webhookError, setWebhookError] = useState<string | null>(null)
  const [webhookUrl, setWebhookUrl] = useState('')
  const [newHookEvents, setNewHookEvents] = useState<string[]>(['run.completed'])
  const [editingHook, setEditingHook] = useState<string | null>(null)
  const [editEvents, setEditEvents] = useState<string[]>([])
  const [webhookBusy, setWebhookBusy] = useState(false)
  const [webhookDelete, setWebhookDelete] = useState<api.WebhookEntry | null>(null)
  const webhookLoadingRef = useRef(false)
  // — Custom benchmarks —
  const [customs, setCustoms] = useState<api.CustomBenchmarkMeta[]>([])
  const [customDlg, setCustomDlg] = useState<CustomDlg | null>(null)
  const [customDelete, setCustomDelete] = useState<api.CustomBenchmarkMeta | null>(null)
  const customPanelRef = useRef<HTMLDivElement>(null)

  // Keep Tab cycling inside the custom-benchmark dialog and give it dialog semantics.
  const trapDialogTab = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') { e.stopPropagation(); setCustomDlg(null); return }
    if (e.key !== 'Tab') return
    const root = customPanelRef.current
    if (!root) return
    const focusable = Array.from(
      root.querySelectorAll<HTMLElement>('button, [href], input, textarea, select, [tabindex]:not([tabindex="-1"])')
    ).filter(el => !el.hasAttribute('disabled') && el.tabIndex !== -1)
    if (focusable.length === 0) return
    const first = focusable[0]
    const last = focusable[focusable.length - 1]
    const active = document.activeElement
    if (e.shiftKey && active === first) { e.preventDefault(); last.focus() }
    else if (!e.shiftKey && active === last) { e.preventDefault(); first.focus() }
  }

  const loadCustoms = () =>
    api.listCustomBenchmarks().then(r => setCustoms(r.benchmarks || [])).catch(() => setCustoms([]))

  const showStorage = () => {
    setStorageLoading(true)
    api.getStorageLocations()
      .then(r => setStorage(r))
      .catch(err => toast({ title: 'Could not load storage locations', description: String(err?.message || err), variant: 'error' }))
      .finally(() => setStorageLoading(false))
  }

  const openStorage = (loc: api.StorageLocation) => {
    setStorageOpening(loc.key)
    api.openStorageFolder(loc.key)
      .then(() => toast({ title: 'Folder opened', description: loc.label, variant: 'success' }))
      .catch(err => toast({
        title: 'Could not open folder',
        description: String(err?.message || err).includes('403')
          ? 'Open folders from the server machine itself.'
          : String(err?.message || err),
        variant: 'error',
      }))
      .finally(() => setStorageOpening(null))
  }

  const errText = (e: unknown) => e instanceof Error ? e.message : String(e)

  const loadWebhooks = async (force = false): Promise<void> => {
    if (webhookLoadingRef.current && !force) return
    webhookLoadingRef.current = true
    setWebhooksLoading(true)
    setWebhookError(null)
    try {
      const [options, list] = await Promise.all([api.listWebhookEvents(), api.listWebhooks()])
      setWebhookEvents(options.events || [])
      setWebhooks(list.webhooks || [])
      setWebhooksLoaded(true)
    } catch (e) {
      setWebhookError(errText(e))
    } finally {
      webhookLoadingRef.current = false
      setWebhooksLoading(false)
    }
  }

  const ensureWebhooks = () => { if (!webhooksLoaded) void loadWebhooks() }

  const toggleEvent = (id: string, current: string[], setter: (next: string[]) => void) => {
    setter(current.includes(id) ? current.filter(x => x !== id) : [...current, id])
  }

  const addWebhook = async () => {
    const url = webhookUrl.trim()
    if (!url) {
      toast({ title: 'Enter a webhook URL', description: 'A full http(s) endpoint is required.', variant: 'error' })
      return
    }
    setWebhookBusy(true)
    try {
      await api.registerWebhook(url, newHookEvents)
      setWebhookUrl('')
      setNewHookEvents(['run.completed'])
      await loadWebhooks(true)
      toast({ title: 'Webhook added', description: 'Selected run events will be sent to this endpoint.', variant: 'success' })
    } catch (e) {
      toast({ title: 'Could not add webhook', description: errText(e), variant: 'error' })
    } finally {
      setWebhookBusy(false)
    }
  }

  const saveHookEvents = async (id: string) => {
    setWebhookBusy(true)
    try {
      await api.updateWebhookEvents(id, editEvents)
      setEditingHook(null)
      await loadWebhooks(true)
      toast({ title: 'Webhook events updated', variant: 'success' })
    } catch (e) {
      toast({ title: 'Could not update webhook', description: errText(e), variant: 'error' })
    } finally {
      setWebhookBusy(false)
    }
  }

  const deleteHook = async () => {
    if (!webhookDelete) return
    const target = webhookDelete
    setWebhookBusy(true)
    try {
      await api.deleteWebhook(target.id)
      await loadWebhooks(true)
      toast({ title: 'Webhook deleted', description: maskWebhookUrl(target.url), variant: 'success' })
    } catch (e) {
      toast({ title: 'Could not delete webhook', description: errText(e), variant: 'error' })
    } finally {
      setWebhookBusy(false)
      setWebhookDelete(null)
    }
  }

  // Keep events that were registered before their id was added to the catalog.
  const webhookEventOptions: api.WebhookEventOption[] = (() => {
    const byId = new Map<string, string>()
    for (const option of webhookEvents) byId.set(option.id, option.label || option.id)
    for (const hook of webhooks) for (const id of hook.events || []) if (!byId.has(id)) byId.set(id, id)
    if (!byId.has('run.completed')) byId.set('run.completed', 'run.completed')
    return Array.from(byId, ([id, label]) => ({ id, label })).sort((a, b) => a.id.localeCompare(b.id))
  })()

  useEffect(() => {
    api.authStatus().then(r => { setLanSet(r.password_set); setLanEnabled(r.lan_enabled !== false) }).catch(() => { setLanSet(null); setLanEnabled(null) })
    api.getMcpInfo().then(setMcp).catch(() => setMcp(null))
    api.getHfToken().then(r => {
      const t = (r as { token?: string }).token || ''
      if (t.includes('*')) { setHfToken(''); setHfSaved(true) }
      else { setHfToken(t); setHfSaved(!!t) }
    }).catch(() => {})
    api.getLeaderboardSettings().then((d: { api_key?: string }) => {
      const k = d.api_key || ''
      if (k.includes('*')) { setLbKey(''); setLbSaved(true) }
      else { setLbKey(k); setLbSaved(!!k) }
    }).catch(() => {})
    loadCustoms()
  }, [])

  const savePassword = async () => {
    if (!newPw || newPw !== newPw2) {
      toast({ title: 'Passwords do not match', description: 'Type the same password twice.', variant: 'error' })
      return
    }
    try {
      await api.authSetup(newPw)
      setLanSet(true); setNewPw(''); setNewPw2('')
      toast({ title: 'Password set', description: 'LAN visitors will now see the login screen.', variant: 'success' })
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e)
      toast({ title: 'Could not set password', description: msg.includes('403') ? 'Set the password from the server machine itself, not over the network.' : msg, variant: 'error' })
    }
  }

  const saveHfToken = async () => {
    // A blank submit used to report success even though nothing was stored.
    if (!hfToken.trim()) {
      const msg = 'Enter a HuggingFace token before saving.'
      setHfError(msg)
      toast({ title: 'Token not saved', description: msg, variant: 'warning' })
      return
    }
    setHfError(null)
    try {
      await api.setHfToken(hfToken)
      setHfSaved(!!hfToken)
      toast({ title: 'HuggingFace token saved', variant: 'success' })
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e)
      setHfError(`Could not save token: ${msg}`)
      toast({ title: 'Could not save HuggingFace token', description: msg, variant: 'error' })
    }
  }

  const forgetToken = () => {
    try { localStorage.removeItem('bm_lan_token') } catch { /* ignore */ }
    toast({ title: 'Logged out of this browser', description: 'This browser will ask for the LAN password again next visit. Other devices keep their pass.', variant: 'success' })
  }

  const toggleLan = async () => {
    if (lanEnabled === null) return
    const next = !lanEnabled
    setLanEnabled(next)
    try {
      const r = await api.setLanAccess(next)
      setLanEnabled(r.enabled)
      toast({
        title: next ? 'LAN access turned on' : 'LAN access turned off',
        description: next
          ? 'Network visitors can reach the login screen (password required).'
          : 'Every network request is refused — existing LAN sessions were logged out too.',
        variant: 'success',
      })
    } catch (e: unknown) {
      setLanEnabled(!next)
      const msg = e instanceof Error ? e.message : String(e)
      toast({ title: 'Could not update LAN access', description: msg.includes('403') ? 'Change this from the server machine itself, not over the network.' : msg, variant: 'error' })
    }
  }

  // — Custom benchmark handlers —

  const openEditCustom = async (meta: api.CustomBenchmarkMeta) => {
    try {
      const doc = await api.getCustomBenchmark(meta.slug)
      setCustomDlg({
        mode: 'edit', slug: meta.slug,
        name: doc.name || '', description: doc.description || '', category: doc.category || 'Custom',
        json: JSON.stringify(doc, null, 2), errors: [], busy: false,
      })
    } catch (e: unknown) {
      toast({ title: 'Could not load benchmark', description: e instanceof Error ? e.message : String(e), variant: 'error' })
    }
  }

  const validateCustom = async () => {
    if (!customDlg) return
    let doc: Record<string, unknown>
    try {
      doc = buildCustomDoc(customDlg)
    } catch (e: unknown) {
      setCustomDlg({ ...customDlg, errors: [e instanceof Error ? e.message : String(e)], busy: false })
      return
    }
    try {
      const r = await api.validateCustomBenchmark(doc)
      setCustomDlg({ ...customDlg, errors: r.errors || [], busy: false })
      if (r.ok) toast({ title: 'Definition is valid', description: `${r.samples} sample${r.samples === 1 ? '' : 's'} — ready to save.`, variant: 'success' })
    } catch (e: unknown) {
      setCustomDlg({ ...customDlg, errors: parseValidationErrors(e), busy: false })
    }
  }

  const saveCustom = async () => {
    if (!customDlg) return
    let doc: Record<string, unknown>
    try {
      doc = buildCustomDoc(customDlg)
    } catch (e: unknown) {
      setCustomDlg({ ...customDlg, errors: [e instanceof Error ? e.message : String(e)], busy: false })
      return
    }
    setCustomDlg({ ...customDlg, errors: [], busy: true })
    try {
      if (customDlg.mode === 'edit') await api.updateCustomBenchmark(customDlg.slug, doc)
      else await api.createCustomBenchmark(doc)
      api.invalidateBenchmarksCache() // Run tab refetches on next visit
      setCustomDlg(null)
      await loadCustoms()
      toast({ title: 'Custom benchmark saved', description: 'It is now selectable on the Run tab under the Custom category.', variant: 'success' })
    } catch (e: unknown) {
      setCustomDlg({ ...customDlg, errors: parseValidationErrors(e), busy: false })
    }
  }

  const deleteCustom = async () => {
    if (!customDelete) return
    try {
      await api.deleteCustomBenchmark(customDelete.slug)
      api.invalidateBenchmarksCache()
      toast({ title: 'Custom benchmark deleted', description: `${customDelete.name} is no longer on the Run tab. Past runs are kept.`, variant: 'success' })
      await loadCustoms()
    } catch (e: unknown) {
      toast({ title: 'Delete failed', description: e instanceof Error ? e.message : String(e), variant: 'error' })
    }
    setCustomDelete(null)
  }

  return (
    <div className="flex gap-6 max-w-[1360px] w-full">
      <aside className="hidden lg:block w-44 shrink-0">
        <nav className="sticky top-[76px] space-y-0.5 py-1" aria-label="Settings sections">
          <div className="text-[10px] font-semibold tracking-widest uppercase text-muted-foreground px-2 pb-1.5">On this page</div>
          {SECTIONS.map(sec => (
            <button
              key={sec.id}
              onClick={() => document.getElementById(sec.id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })}
              className="block w-full text-left text-xs px-2 py-1.5 rounded-md text-muted-foreground hover:text-foreground hover:bg-muted transition-colors"
            >
              {sec.label}
            </button>
          ))}
        </nav>
      </aside>
      <div className="grid gap-5 flex-1 min-w-0 max-w-[1300px] grid-cols-1 xl:grid-cols-2 items-start">
      <Section id="run-defaults" title="Run defaults" desc="Starting values for every new run. You can still override them per run on the Run tab.">
        <div className="grid sm:grid-cols-2 gap-4">
          <Row label="Temperature" hint="Applied only when Use custom temperature is on — otherwise the model default is used.">
            <div className="flex items-center gap-3">
              <input
                type="range" min={0} max={1} step={0.05} value={rd.temperature}
                onChange={e => set({ runDefaults: { temperature: parseFloat(e.target.value) } })}
                className="flex-1" aria-label="Default temperature"
              />
              <span className="text-xs font-mono w-10 text-right">{rd.temperature.toFixed(2)}</span>
            </div>
            <label className="mt-2 flex items-center gap-2 text-xs">
              <input type="checkbox" checked={rd.useCustomTemp} onChange={e => set({ runDefaults: { useCustomTemp: e.target.checked } })} />
              Use custom temperature
            </label>
          </Row>
          <Row label="Max tokens" hint="Upper bound per model answer.">
            <input
              type="number" min={256} max={131072} step={256} value={rd.maxTokens}
              onChange={e => set({ runDefaults: { maxTokens: Math.max(256, parseInt(e.target.value) || 8192) } })}
              className={inputCls} aria-label="Default max tokens"
            />
          </Row>
        </div>
        <Row label="System prompt" hint="Sent with every run unless you change it on the Run tab.">
          <textarea
            value={rd.systemPrompt} rows={2}
            onChange={e => set({ runDefaults: { systemPrompt: e.target.value } })}
            className={`${inputCls} h-auto py-2`} aria-label="Default system prompt"
          />
        </Row>
        <div className="grid sm:grid-cols-3 gap-4">
          <label className="flex items-center gap-2 text-xs">
            <input type="checkbox" checked={rd.quickTest} onChange={e => set({ runDefaults: { quickTest: e.target.checked } })} />
            Quick test by default
          </label>
          <label className="flex items-center gap-2 text-xs">
            <input type="checkbox" checked={rd.disableRepDetection} onChange={e => set({ runDefaults: { disableRepDetection: e.target.checked } })} />
            Disable loop detection
          </label>
          <Row label="NIAHS / RULER context length">
            <input
              type="number" min={1000} max={250000} step={1000} value={rd.contextLength}
              onChange={e => set({ runDefaults: { contextLength: Math.min(250000, Math.max(1000, parseInt(e.target.value) || 65536)) } })}
              className={inputCls} aria-label="Default NIAHS / RULER context length"
            />
          </Row>
        </div>
      </Section>

      <Section id="resilience" title="Connection resilience" desc="How BenchMax handles a model that goes quiet mid-answer. Stored with every new run — the server clamps out-of-range values.">
        <div className="grid sm:grid-cols-2 gap-4">
          <Row label={`Stream timeout — ${rd.streamTimeout}s`} hint="Max silence from the model before a sample is declared stalled (30s–60min). Long-context models need more.">
            <input
              type="range" min={30} max={3600} step={30} value={rd.streamTimeout}
              onChange={e => set({ runDefaults: { streamTimeout: parseInt(e.target.value) || 300 } })}
              className="w-full" aria-label="Default stream timeout"
            />
          </Row>
          <Row label={`Stream retries — ${rd.streamRetries}`} hint="Extra attempts per stalled stream before the sample is skipped (0–5).">
            <input
              type="range" min={0} max={5} step={1} value={rd.streamRetries}
              onChange={e => set({ runDefaults: { streamRetries: parseInt(e.target.value) || 1 } })}
              className="w-full" aria-label="Default stream retries"
            />
          </Row>
        </div>
      </Section>

      <Section id="live-updates" title="Live updates" desc="How often the dashboard refreshes. Lower is livelier; higher saves CPU and database load. Applies instantly.">
        <div className="grid sm:grid-cols-3 gap-4">
          <Row label={`Run progress — ${s.runPollMs / 1000}s`} hint="Fallback when streaming is unavailable.">
            <input
              type="range" min={1000} max={10000} step={1000} value={s.runPollMs}
              onChange={e => set({ runPollMs: parseInt(e.target.value) || 3000 })}
              className="w-full" aria-label="Run poll interval"
            />
          </Row>
          <Row label={`Hardware telemetry — ${s.hardwarePollMs / 1000}s`} hint="CPU/RAM/GPU gauges and history.">
            <input
              type="range" min={1000} max={30000} step={1000} value={s.hardwarePollMs}
              onChange={e => set({ hardwarePollMs: parseInt(e.target.value) || 3000 })}
              className="w-full" aria-label="Hardware poll interval"
            />
          </Row>
          <Row label={`Server health — ${s.healthPollMs / 1000}s`} hint="Online/offline pill in the footer.">
            <input
              type="range" min={15000} max={120000} step={15000} value={s.healthPollMs}
              onChange={e => set({ healthPollMs: parseInt(e.target.value) || 30000 })}
              className="w-full" aria-label="Health check interval"
            />
          </Row>
        </div>
        <Row label="Default export format" hint="Used by one-click exports across History and Leaderboard.">
          <select
            value={s.exportFormat}
            onChange={e => set({ exportFormat: e.target.value as 'CSV' | 'JSON' | 'XLSX' })}
            className={`${inputCls} max-w-[220px]`} aria-label="Default export format"
          >
            <option value="CSV">CSV</option>
            <option value="JSON">JSON</option>
            <option value="XLSX">Excel</option>
          </select>
        </Row>
        <div>
          <label className="flex items-center gap-2 text-xs">
            <input
              type="checkbox" checked={s.notifyOnRunComplete}
              onChange={e => {
                const on = e.target.checked
                set({ notifyOnRunComplete: on })
                if (on) {
                  try {
                    if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
                      void Notification.requestPermission()
                    }
                  } catch { /* permission prompt unavailable — in-app toast still works */ }
                }
              }}
            />
            Notify when a run finishes<Hint text="Desktop notification if permission was granted, plus an in-app toast." />
          </label>
        </div>
      </Section>

      <Section id="appearance" title="Appearance" desc="Theme applies instantly and is remembered on this browser." wide>
        <div className="grid gap-4 sm:grid-cols-2">
          {(['light', 'dark'] as const).map(family => (
            <div key={family}>
              <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground mb-2">{family === 'light' ? 'Light family' : 'Dark family'}</h3>
              <div className="flex flex-col gap-2">
                {THEMES.filter(t => t.family === family).map(t => {
                  const active = state.theme === t.id
                  return (
                    <button
                      key={t.id}
                      onClick={() => dispatch({ type: 'SET_THEME', payload: t.id })}
                      aria-pressed={active}
                      className={`flex items-center gap-3 rounded-lg border px-3 py-2.5 text-left transition-colors ${active ? 'border-[var(--ring)] bg-muted/60 ring-2 ring-[var(--ring)]' : 'border-border hover:border-[var(--border-strong)] hover:bg-muted/40'}`}
                    >
                      <span aria-hidden="true" className="flex -space-x-1.5 shrink-0">
                        {t.swatches.map((hex, i) => (
                          <span key={i} className="w-5 h-5 rounded-full border border-black/20 dark:border-white/20" style={{ background: hex }} />
                        ))}
                      </span>
                      <span className="min-w-0">
                        <span className="flex items-center gap-2 text-xs font-semibold leading-tight">
                          {t.name}
                          {active && <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-[var(--primary-soft)] text-[var(--primary)] dark:text-[var(--primary-light)] font-medium">Active</span>}
                        </span>
                        <span className="block text-[11px] text-muted-foreground leading-snug mt-0.5">{t.desc}</span>
                      </span>
                    </button>
                  )
                })}
              </div>
            </div>
          ))}
        </div>
        <label className="flex items-center gap-2 text-xs">
          <input
            type="checkbox" checked={s.telemetryPausedByDefault}
            onChange={e => set({ telemetryPausedByDefault: e.target.checked })}
          />
          Pause hardware telemetry by default
        </label>
      </Section>

      <Section id="provider" title="Provider" desc="Default server address for fresh sessions. Changing it also updates the Connection tab right now.">
        <Row label="Default provider URL" hint="LM Studio, Ollama, or any OpenAI-compatible endpoint.">
          <input
            value={s.providerUrl}
            onChange={e => {
              set({ providerUrl: e.target.value })
              dispatch({ type: 'SET_CONNECTION', payload: { apiUrl: e.target.value } })
            }}
            className={`${inputCls} max-w-[420px] font-mono`} aria-label="Default provider URL"
          />
        </Row>
      </Section>

      <Section id="access" title="Access & secrets" desc="Who can reach this server, and the keys it stores. Provider API keys are never stored — they travel in memory only.">
        <div>
          <div className="flex items-center justify-between gap-4">
            <div className="min-w-0">
              <span className="text-xs font-medium">LAN access<Hint text={<>Instant — no restart. Your own browser on this PC is never affected; turning it off logs out all network visitors. Serving the network at all still needs a start with <code className="font-mono">BENCHMAX_HOST=0.0.0.0</code> (or <code className="font-mono">py cli.py serve --host 0.0.0.0</code>) — without that this switch has no door to guard.</>} /></span>
              <span className="block text-[11px] text-muted-foreground mt-0.5">
                {lanEnabled === null
                  ? 'Checking…'
                  : lanEnabled
                    ? 'On — devices on your network can reach this server (password required).'
                    : 'Off — every network request is refused, even with a valid password.'}
              </span>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={lanEnabled === true}
              aria-label="LAN access"
              disabled={lanEnabled === null}
              onClick={() => void toggleLan()}
              className={`relative inline-flex h-6 w-11 shrink-0 rounded-full border transition-colors ${lanEnabled ? 'bg-primary border-transparent' : 'bg-muted border-border'} ${lanEnabled === null ? 'opacity-50' : 'cursor-pointer'}`}
            >
              <span className={`absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-transform ${lanEnabled ? 'translate-x-[22px]' : 'translate-x-0.5'}`} />
            </button>
          </div>
        </div>
        <div>
          <span className="text-xs font-medium">LAN password<Hint text={<>Setting works only from the server machine itself. Forgotten password? Stop the server, delete <code className="font-mono">records/.lan_password</code>, restart.</>} /></span>
          <span className="block text-[11px] text-muted-foreground mt-0.5">
            {lanSet === null ? 'Checking…' : lanSet
              ? 'Set — network visitors see a login screen.'
              : lanEnabled === false
                ? 'Not set — LAN access is off, so network visitors are refused anyway.'
                : 'Not set — network visitors can never log in (no password yet). Setting one lets password-holders in.'}
          </span>
          <div className="mt-1.5 flex flex-wrap items-center gap-2">
            <input
              type="password" value={newPw} onChange={e => setNewPw(e.target.value)}
              placeholder="New password" className={`${inputCls} max-w-[220px]`} aria-label="New LAN password"
            />
            <input
              type="password" value={newPw2} onChange={e => setNewPw2(e.target.value)}
              placeholder="Repeat password" className={`${inputCls} max-w-[220px]`} aria-label="Repeat LAN password"
            />
            <button onClick={savePassword} className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)]">
              Set password
            </button>
            <button onClick={forgetToken} title="Delete the saved pass stored in this browser — you'll enter the LAN password again next visit. Other devices keep their pass." className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted">
              Log out of this browser
            </button>
          </div>
        </div>
        <div className="grid sm:grid-cols-2 gap-4">
          <div>
            <span className="text-xs font-medium">HuggingFace token <Hint text="Needed to download gated datasets." />{hfSaved && <span className="ml-1 text-[10px] px-1.5 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 dark:bg-emerald-950/30 dark:text-emerald-300 dark:border-emerald-900">saved</span>}</span>
            <div className="mt-1.5 flex gap-2">
              <input
                type="password" value={hfToken} onChange={e => { setHfToken(e.target.value); if (hfError) setHfError(null) }}
                placeholder={hfSaved ? 'Saved — type to replace' : 'hf_…'} className={inputCls} aria-label="HuggingFace token"
                aria-invalid={!!hfError} aria-describedby={hfError ? 'hf-token-error' : undefined}
              />
              <button
                onClick={() => void saveHfToken()}
                className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)] shrink-0"
              >
                Save
              </button>
            </div>
            {hfError && <p id="hf-token-error" role="alert" className="mt-1 text-[11px] text-red-600 dark:text-red-400">{hfError}</p>}
          </div>
          <div>
            <span className="text-xs font-medium">Leaderboard key <Hint text="Needed for online leaderboard sync." />{lbSaved && <span className="ml-1 text-[10px] px-1.5 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 dark:bg-emerald-950/30 dark:text-emerald-300 dark:border-emerald-900">saved</span>}</span>
            <div className="mt-1.5 flex gap-2">
              <input
                type="password" value={lbKey} onChange={e => setLbKey(e.target.value)}
                placeholder={lbSaved ? 'Saved — type to replace' : 'API key'} className={inputCls} aria-label="Leaderboard API key"
              />
              <button
                onClick={async () => { await api.saveLeaderboardSettings(lbKey); setLbSaved(!!lbKey); toast({ title: 'Leaderboard key saved', variant: 'success' }) }}
                className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)] shrink-0"
              >
                Save
              </button>
            </div>
          </div>
        </div>
      </Section>

      <Section id="mcp" title="AI access (MCP)" desc="Let AI apps (Claude, Cursor, VS Code, OpenCode) drive BenchMax for you. One click connects them all." wide>
        <div>
          <span className="text-xs font-medium">Status</span>
          <span className="block text-[11px] text-muted-foreground mt-0.5">
            {mcp === null ? 'Checking…' : mcp.mounted
              ? `Live — ${mcp.tools.length} tools (${mcp.tools.join(', ')}).`
              : 'Not mounted — the server started without the MCP package; reinstall requirements.'}
          </span>
        </div>
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              onClick={async () => {
                try {
                  const r = await api.installMcp({ clients: ['all'], url: window.location.origin })
                  const names = Object.keys(r.configs).join(', ')
                  setMcpInstalled(`Connected ${names}. Restart your AI app to pick it up.`)
                  toast({ title: 'MCP installed', description: `Wrote configs for ${names}.`, variant: 'success' })
                } catch (e: unknown) {
                  const msg = e instanceof Error ? e.message : String(e)
                  toast({ title: 'Install failed', description: msg.includes('403') ? 'Click this from the server machine itself, not over the network.' : msg, variant: 'error' })
                }
              }}
              className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)]"
            >
              Connect all my apps
            </button>
            <Hint text={<>Writes BenchMax into the settings of Claude Desktop, OpenCode, Cursor, and VS Code on this machine. Same as running <code className="font-mono">{mcp?.install_command ?? 'py cli.py install-mcp --client all'}</code>. Only works from the server machine itself.</>} />
            {mcpInstalled && <span className="text-[11px] text-muted-foreground">{mcpInstalled}</span>}
          </div>
        </div>
        {mcp !== null && (
          <details>
            <summary className="text-xs font-medium cursor-pointer hover:text-foreground">Manual setup (paste the config yourself)</summary>
            <div className="mt-3 space-y-4">
              <div className="grid sm:grid-cols-2 gap-4">
                <div>
                  <span className="text-xs font-medium">Remote endpoint<Hint text="Streamable HTTP. LAN clients must send your Bearer token." /></span>
                  <div className="mt-1.5 flex items-center gap-1">
                    <input readOnly value={`${window.location.origin}${mcp.endpoint}`} className={`${inputCls} font-mono`} aria-label="MCP endpoint URL" />
                    <CopyButton value={`${window.location.origin}${mcp.endpoint}`} />
                  </div>
                </div>
                <div>
                  <span className="text-xs font-medium">Local command (stdio)<Hint text="What the app launches on the server machine." /></span>
                  <div className="mt-1.5 flex items-center gap-1">
                    <input readOnly value={mcp.stdio_command.join(' ')} className={`${inputCls} font-mono`} aria-label="MCP stdio command" />
                    <CopyButton value={mcp.stdio_command.join(' ')} />
                  </div>
                </div>
              </div>
              <div>
                <span className="text-xs font-medium">App config<Hint text="Pick your app, copy into its MCP settings file." /></span>
                <div className="mt-1.5 flex flex-wrap items-center gap-2">
                  <select
                    value={mcpClient} onChange={e => setMcpClient(e.target.value)}
                    className={`${inputCls} max-w-[220px]`} aria-label="MCP client app"
                  >
                    <option value="claude">Claude Desktop</option>
                    <option value="opencode">OpenCode</option>
                    <option value="cursor">Cursor</option>
                    <option value="vscode">VS Code</option>
                  </select>
                  <CopyButton value={mcpSnippet(mcp, mcpClient, window.location.origin)} />
                </div>
                <pre className="mt-1.5 max-h-44 overflow-auto rounded-lg border border-border bg-muted/40 p-3 text-[11px] font-mono whitespace-pre-wrap">{mcpSnippet(mcp, mcpClient, window.location.origin)}</pre>
              </div>
            </div>
          </details>
        )}
      </Section>

      <Section id="webhooks" title="Webhooks" desc="Send run lifecycle events to your own HTTP endpoint. BenchMax POSTs JSON with the event id and run details." wide hint="Webhook URLs are masked in the list. Event types load when you open this panel, not on page load.">
        <div className="space-y-4" onFocusCapture={ensureWebhooks} onClick={ensureWebhooks}>
          <div>
            <span className="text-xs font-medium">Add a webhook</span>
            <div className="mt-1.5 flex flex-wrap gap-2">
              <input value={webhookUrl} onChange={e => setWebhookUrl(e.target.value)}
                placeholder="https://example.com/benchmax-hook"
                className={`${inputCls} max-w-[420px] font-mono`} aria-label="Webhook URL" />
              <button onClick={() => void addWebhook()} disabled={webhookBusy}
                className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)] disabled:opacity-50">
                Add webhook
              </button>
            </div>
          </div>
          <div>
            <span className="text-xs font-medium">Subscribe to events <Hint text="Pick one or more events. run.completed is selected by default." /></span>
            {webhooksLoaded ? (
              <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1.5">
                {webhookEventOptions.map(option => (
                  <label key={option.id} className="flex items-center gap-1.5 text-[11px]">
                    <input type="checkbox" checked={newHookEvents.includes(option.id)}
                      onChange={() => toggleEvent(option.id, newHookEvents, setNewHookEvents)} />
                    <span className="font-mono">{option.id}</span>
                    {option.label !== option.id && <span className="text-muted-foreground">— {option.label}</span>}
                  </label>
                ))}
              </div>
            ) : (
              <p className="mt-1.5 text-[11px] text-muted-foreground">
                {webhooksLoading ? 'Loading event types…' : 'Click anywhere in this panel to load event types.'}
              </p>
            )}
          </div>
          {webhookError && (
            <div role="alert" className="flex flex-wrap items-center gap-2 rounded-lg border border-red-200 bg-red-50 p-2 text-[11px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-400">
              <span>Could not load webhooks: {webhookError}</span>
              <button onClick={() => void loadWebhooks(true)}
                className="px-2 py-1 rounded border border-current text-[11px] hover:bg-red-100 dark:hover:bg-red-950/50">Retry</button>
            </div>
          )}
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-medium">Registered webhooks</span>
              <button onClick={() => void loadWebhooks(true)} disabled={webhooksLoading}
                className="px-2 py-1 rounded border border-border text-[11px] hover:bg-muted disabled:opacity-60">
                {webhooksLoading ? 'Loading…' : 'Refresh'}
              </button>
            </div>
            {!webhooksLoaded && !webhookError && (
              <p className="mt-2 text-[11px] text-muted-foreground">No webhooks loaded yet. Click this panel or press Refresh.</p>
            )}
            {webhooksLoaded && !webhookError && webhooks.length === 0 && (
              <p className="mt-2 text-[11px] text-muted-foreground">No webhooks registered yet. Add one above to receive run events.</p>
            )}
            {webhooks.length > 0 && (
              <ul className="mt-2 divide-y divide-border rounded-lg border border-border">
                {webhooks.map(hook => (
                  <li key={hook.id} className="px-3 py-2">
                    <div className="flex flex-wrap items-start gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="break-all font-mono text-[11px]">{maskWebhookUrl(hook.url)}</div>
                        <div className="mt-1 flex flex-wrap gap-1">
                          {hook.events && hook.events.length ? hook.events.map(ev => (
                            <span key={ev} className="rounded-full border border-border px-1.5 py-0.5 font-mono text-[10px]">{ev}</span>
                          )) : <span className="text-[10px] text-muted-foreground">No events subscribed</span>}
                        </div>
                      </div>
                      <button onClick={() => { setEditingHook(hook.id); setEditEvents([...(hook.events || [])]) }}
                        className="px-2 py-1 rounded border border-border text-[11px] hover:bg-muted">Edit events</button>
                      <button onClick={() => setWebhookDelete(hook)}
                        className="px-2 py-1 rounded border border-red-200 text-[11px] text-red-600 hover:bg-red-50 dark:border-red-900 dark:text-red-400 dark:hover:bg-red-950/30">Delete</button>
                    </div>
                    {editingHook === hook.id && (
                      <div className="mt-2 rounded-lg border border-border bg-muted/30 p-2">
                        <div className="flex flex-wrap gap-x-4 gap-y-1.5">
                          {webhookEventOptions.map(option => (
                            <label key={option.id} className="flex items-center gap-1.5 text-[11px]">
                              <input type="checkbox" checked={editEvents.includes(option.id)}
                                onChange={() => toggleEvent(option.id, editEvents, setEditEvents)} />
                              <span className="font-mono">{option.id}</span>
                            </label>
                          ))}
                        </div>
                        <div className="mt-2 flex gap-2">
                          <button onClick={() => void saveHookEvents(hook.id)} disabled={webhookBusy}
                            className="px-3 py-1 rounded-lg bg-primary text-white text-[11px] font-medium disabled:opacity-50">Save</button>
                          <button onClick={() => setEditingHook(null)}
                            className="px-3 py-1 rounded border border-border text-[11px] hover:bg-muted">Cancel</button>
                        </div>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </Section>

      <Section id="updates" title="Updates" desc="BenchMax checks GitHub releases for a newer version. No auto-install — you always choose.">
        <label className="flex items-center gap-2 text-xs">
          <input
            type="checkbox" checked={s.updateCheckEnabled}
            onChange={e => set({ updateCheckEnabled: e.target.checked })}
          />
          Check for updates automatically (at most once a day)
        </label>
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={async () => {
              try {
                const v = await api.getVersion(true)
                try { localStorage.setItem('bm_update_last_check', String(Date.now())) } catch { /* ignore */ }
                toast({
                  title: v.update_available ? `v${v.latest} available` : 'Up to date',
                  description: v.update_available ? 'See the banner at the top of the page.' : `You are on v${v.current}.`,
                  variant: v.update_available ? 'warning' : 'success',
                })
              } catch {
                toast({ title: 'Update check failed', description: 'Could not reach GitHub releases (offline?).', variant: 'error' })
              }
            }}
            className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted"
          >
            Check now
          </button>
            <span className="inline-flex items-center text-[11px] text-muted-foreground">Once a day at most<Hint text="Checking contacts api.github.com once a day at most. Turn it off for a fully offline app." /></span>
        </div>
      </Section>

      <Section id="data" title="Data" desc="Your runs and settings live under the server's BenchMax data folder." hint="Back up by stopping the server and copying the database file shown below. Deleting runs happens on the History tab, where each row can be reviewed first.">
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={() => {
              api.downloadAuthorized(`/export/history?format=${s.exportFormat}`, `all_history.${s.exportFormat === 'XLSX' ? 'xlsx' : s.exportFormat.toLowerCase()}`)
                .catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
            }}
            className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)]"
          >
            Download full history ({s.exportFormat})
          </button>
          <button
            onClick={() => {
              try {
                const blob = new Blob([JSON.stringify(state.settings, null, 2)], { type: 'application/json' })
                const url = URL.createObjectURL(blob)
                const a = document.createElement('a')
                a.href = url
                a.download = 'benchmax-settings.json'
                a.click()
                URL.revokeObjectURL(url)
                toast({ title: 'Settings exported', description: 'Keep the file to restore or share this setup.', variant: 'success' })
              } catch {
                toast({ title: 'Export failed', description: 'Could not build the settings file.', variant: 'error' })
              }
            }}
            className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted"
          >
            Export settings
          </button>
          <label className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted cursor-pointer">
            Import settings
            <input
              type="file" accept="application/json" className="hidden"
              aria-label="Import settings file"
              onChange={e => {
                const f = e.target.files?.[0]
                e.target.value = ''
                if (!f) return
                const reader = new FileReader()
                reader.onload = () => {
                  try {
                    const parsed = JSON.parse(String(reader.result)) as Record<string, unknown>
                    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('not an object')
                    // Validate/clamp every key before it reaches state — an
                    // import file may be hand-edited or corrupt.
                    const patch = sanitizeSettingsPatch(parsed)
                    if (!Object.keys(patch).length) throw new Error('no valid BenchMax settings keys found')
                    dispatch({ type: 'SET_SETTINGS', payload: patch })
                    const url = patch.providerUrl
                    if (typeof url === 'string' && url) {
                      dispatch({ type: 'SET_CONNECTION', payload: { apiUrl: url } })
                    }
                    toast({ title: 'Settings imported', description: `Applied from ${f.name}.`, variant: 'success' })
                  } catch (err) {
                    toast({ title: 'Import failed', description: err instanceof Error && err.message.includes('BenchMax') ? 'No valid BenchMax settings keys found in that file.' : `${f.name} is not a BenchMax settings file.`, variant: 'error' })
                  }
                }
                reader.readAsText(f)
              }}
            />
          </label>
          <button
            onClick={() => { dispatch({ type: 'RESET_SETTINGS' }); toast({ title: 'Settings reset', description: 'All defaults restored.', variant: 'success' }) }}
            className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted"
          >
            Reset all settings
          </button>
          <button
            onClick={showStorage}
            disabled={storageLoading}
            className="px-4 py-2 rounded-lg border border-primary/40 text-sm text-primary hover:bg-primary/10 disabled:opacity-60"
          >
            {storageLoading ? 'Finding folders…' : 'Show storage locations'}
          </button>
        </div>
        {storage && (
          <div className="mt-4 space-y-3 rounded-lg border border-border bg-muted/30 p-3">
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span className="rounded-full border border-border px-2 py-0.5 font-medium text-foreground">
                {storage.mode === 'exe' ? 'Standalone .exe' : 'Source checkout'}
              </span>
              <span>
                {storage.mode === 'exe'
                  ? 'Built-in benchmarks are compiled into the executable and quick-test datasets are unpacked on each launch. Use the folders below for your own files.'
                  : 'Running from the repository — benchmark definitions and datasets are plain files on disk.'}
              </span>
            </div>
            <ul className="divide-y divide-border">
              {storage.locations.map(loc => (
                <li key={loc.key} className="flex flex-wrap items-start gap-x-2 gap-y-1 py-2">
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-medium text-foreground">{loc.label}</div>
                    <div className="break-all font-mono text-[11px] text-muted-foreground">
                      {loc.path ?? <span className="italic">Not a loose folder on disk</span>}
                    </div>
                    {loc.note && <div className="text-[11px] text-muted-foreground">{loc.note}</div>}
                    {loc.file_count != null && (
                      <div className="text-[11px] text-muted-foreground">{loc.file_count} JSON file{loc.file_count === 1 ? '' : 's'}</div>
                    )}
                  </div>
                  {loc.path && <CopyButton value={loc.path} />}
                  {loc.kind === 'dir' && loc.exists && (
                    <button
                      onClick={() => openStorage(loc)}
                      disabled={storageOpening === loc.key}
                      aria-label={`Open ${loc.label} folder`}
                      className="px-2 py-1 rounded border border-border text-[11px] hover:bg-muted disabled:opacity-60"
                    >
                      {storageOpening === loc.key ? 'Opening…' : 'Open folder'}
                    </button>
                  )}
                </li>
              ))}
            </ul>
            <details className="text-xs text-muted-foreground">
              <summary className="cursor-pointer hover:text-foreground">All folders searched for datasets</summary>
              <ul className="mt-2 space-y-1 font-mono text-[11px]">
                {storage.dataset_dirs.map((dir, i) => <li key={`${dir}-${i}`}>{dir}</li>)}
              </ul>
            </details>
          </div>
        )}
      </Section>

      <Section id="data-maintenance" title="Data maintenance" desc="Review what is stored on disk and run conservative cleanup jobs. Every destructive action shows a preview first." wide hint="Cleanup never touches benchmark datasets, run history or the live database rows. Loading the overview is read-only.">
        <DataMaintenancePanel />
      </Section>

      <Section id="custom" title="Custom benchmarks" desc="Author your own benchmark as JSON — it appears on the Run tab next to the built-ins." wide hint="Custom benchmarks run locally and use the built-in scorers. Allowed question types: mcq, mcq_multi, exact, exact_multi, constraint, free_form.">
        {customs.length > 0 && (
          <ul className="divide-y divide-border rounded-lg border border-border">
            {customs.map(c => (
              <li key={c.slug} className="flex flex-wrap items-center gap-2 px-3 py-2">
                <div className="min-w-0 flex-1">
                  <span className="text-sm font-medium">{c.name}</span>
                  <span className="ml-2 text-[11px] text-muted-foreground">
                    {c.samples} question{c.samples === 1 ? '' : 's'}
                    {c.updated_at ? ` · updated ${new Date(c.updated_at).toLocaleDateString()}` : ''}
                  </span>
                </div>
                <button
                  onClick={() => openEditCustom(c)}
                  className="px-3 py-1.5 rounded-lg border border-border text-xs hover:bg-muted"
                >
                  Edit
                </button>
                <button
                  onClick={() => setCustomDelete(c)}
                  className="px-3 py-1.5 rounded-lg border border-red-200 text-xs text-red-600 hover:bg-red-50 dark:border-red-900 dark:text-red-400 dark:hover:bg-red-950/30"
                >
                  Delete
                </button>
              </li>
            ))}
          </ul>
        )}
        {customs.length === 0 && (
          <p className="text-xs text-muted-foreground">No custom benchmarks yet. Create one below or import a JSON file.</p>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={() => setCustomDlg(newCustomDlg())}
            className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)]"
          >
            New benchmark
          </button>
        </div>
      </Section>

      <Section id="about" title="About" desc="What this is and where to get help.">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
          <span className="font-mono font-medium text-foreground">BenchMax v{APP_VERSION}</span>
          <span>{BENCHMARK_COUNT} benchmarks · fully local</span>
          <a href="https://github.com/7amzaRando/BenchMax" target="_blank" rel="noreferrer" className="hover:text-foreground underline-offset-4 hover:underline">GitHub</a>
          <a href="https://7amzarando.github.io/BenchMax/docs/" target="_blank" rel="noreferrer" className="hover:text-foreground underline-offset-4 hover:underline">Docs</a>
          <span>License AGPL-3.0</span>
        </div>
      </Section>

      {customDlg && (
        <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4" onClick={() => setCustomDlg(null)}>
          <div ref={customPanelRef} role="dialog" aria-modal="true" aria-labelledby="custom-benchmark-title" onKeyDown={trapDialogTab} onClick={e => e.stopPropagation()} className="w-full max-w-2xl max-h-[90vh] overflow-auto rounded-xl border border-primary/20 bg-card/95 p-6 shadow-2xl animate-fadeInUp">
            <h3 id="custom-benchmark-title" className="text-lg font-bold text-foreground">
              {customDlg.mode === 'edit' ? 'Edit custom benchmark' : 'New custom benchmark'}
              <Hint text="Runs locally against the selected model; scored with the built-in scorers. No code execution." />
            </h3>
            <div className="mt-4 grid sm:grid-cols-3 gap-4">
              <Row label="Name">
                <input value={customDlg.name} onChange={e => setCustomDlg({ ...customDlg, name: e.target.value })} autoFocus
                  className={inputCls} placeholder="My Company Eval" aria-label="Custom benchmark name" />
              </Row>
              <Row label="Category">
                <input value={customDlg.category} onChange={e => setCustomDlg({ ...customDlg, category: e.target.value })}
                  className={inputCls} placeholder="Custom" aria-label="Custom benchmark category" />
              </Row>
              <Row label="Description">
                <input value={customDlg.description} onChange={e => setCustomDlg({ ...customDlg, description: e.target.value })}
                  className={inputCls} placeholder="Internal product questions" aria-label="Custom benchmark description" />
              </Row>
            </div>
            <Row label="Definition (JSON)" hint="Name, category and description above override the same keys in the JSON.">
              <textarea
                value={customDlg.json}
                onChange={e => setCustomDlg({ ...customDlg, json: e.target.value })}
                rows={14} spellCheck={false}
                className={`${inputCls} h-auto py-2 font-mono text-xs`}
                aria-label="Custom benchmark JSON definition"
              />
            </Row>
            {customDlg.errors.length > 0 && (
              <div className="rounded-lg border border-red-200 bg-red-50 p-3 dark:border-red-900 dark:bg-red-950/30">
                <span className="text-xs font-medium text-red-700 dark:text-red-400">Fix these problems:</span>
                <ul className="list-disc pl-5 mt-1 space-y-1 text-xs text-red-700 dark:text-red-400">
                  {customDlg.errors.map((err, i) => <li key={i}>{err}</li>)}
                </ul>
              </div>
            )}
            <div className="mt-4 flex flex-wrap items-center gap-2">
              <button onClick={validateCustom} className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted">
                Validate
              </button>
              <button
                onClick={saveCustom} disabled={customDlg.busy}
                className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)] disabled:opacity-50"
              >
                {customDlg.busy ? 'Saving…' : 'Save'}
              </button>
              <button onClick={() => setCustomDlg(null)} className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted">
                Cancel
              </button>
              <label className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted cursor-pointer">
                Import JSON file
                <input
                  type="file" accept=".json,application/json" className="hidden"
                  aria-label="Import benchmark JSON file"
                  onChange={e => {
                    const f = e.target.files?.[0]
                    e.target.value = ''
                    if (!f) return
                    f.text()
                      .then(text => setCustomDlg(d => (d ? { ...d, json: text } : d)))
                      .catch(() => toast({ title: 'Import failed', description: `Could not read ${f.name}.`, variant: 'error' }))
                  }}
                />
              </label>
            </div>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={customDelete !== null}
        onOpenChange={open => { if (!open) setCustomDelete(null) }}
        title="Delete custom benchmark?"
        description={customDelete ? `${customDelete.name} (${customDelete.samples} questions) will be removed from the Run tab. Past run results stay in your history.` : ''}
        onConfirm={deleteCustom}
        confirmText="Delete"
      />

      <ConfirmDialog
        open={webhookDelete !== null}
        onOpenChange={open => { if (!open) setWebhookDelete(null) }}
        title="Delete webhook?"
        description={webhookDelete ? `${maskWebhookUrl(webhookDelete.url)} will stop receiving run events. This cannot be undone.` : ''}
        onConfirm={() => void deleteHook()}
        confirmText="Delete"
      />
      </div>
    </div>
  )
}
