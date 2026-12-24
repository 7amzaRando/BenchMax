import { useState, useEffect, useRef } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import * as api from '@/lib/api'
import { useToast } from '@/components/ui/toast-provider'
import { useAppDispatch, useAppSelector } from '@/lib/context'
import { errorMessage } from '@/lib/utils'
import { Hint } from '@/components/ui/hint'
import { LoadingState } from '@/components/ui/loading-state'

const PROVIDERS: { label: string; url: string; needsKey: boolean; desc: string }[] = [
  { label: 'LM Studio',  url: 'http://127.0.0.1:1234/v1',        needsKey: false, desc: 'Local · default' },
  { label: 'Ollama',     url: 'http://127.0.0.1:11434/v1',      needsKey: false, desc: 'Local' },
  { label: 'OpenAI',     url: 'https://api.openai.com/v1',      needsKey: true,  desc: 'Cloud' },
  { label: 'OpenRouter', url: 'https://openrouter.ai/api/v1',   needsKey: true,  desc: 'Cloud · 300+ models' },
  { label: 'Groq',       url: 'https://api.groq.com/openai/v1', needsKey: true,  desc: 'Cloud · fast' },
  { label: 'DeepSeek',   url: 'https://api.deepseek.com/v1',    needsKey: true,  desc: 'Cloud' },
  { label: 'AIMLAPI',    url: 'https://api.aimlapi.com/v1',     needsKey: true,  desc: 'Cloud' },
  { label: 'SiliconFlow',url: 'https://api.siliconflow.cn/v1',  needsKey: true,  desc: 'Cloud · CN' },
]

export default function ConnectionTab() {
  const connection = useAppSelector(s => s.connection)
  const dispatch = useAppDispatch()
  const { toast } = useToast()
  const [connecting, setConnecting] = useState(false)
  const [connectError, setConnectError] = useState('')
  const hfTokenRef = useRef<string | null>(null)
  const [datasets, setDatasets] = useState<api.DatasetEntry[]>([])
  const [datasetsLoading, setDatasetsLoading] = useState(false)
  const [installJob, setInstallJob] = useState<api.InstallJob | null>(null)
  const installJobRef = useRef<api.InstallJob | null>(null)
  const installTerminalRef = useRef<string | null>(null)
  const installActive = !!installJob && (installJob.status === 'queued' || installJob.status === 'running')
  const [hfToken, setHfToken] = useState('')
  const [hfTokenSet, setHfTokenSet] = useState(false)
  const [showExitConfirm, setShowExitConfirm] = useState(false)
  const [exitMsg, setExitMsg] = useState('')
  const [dockerLoading, setDockerLoading] = useState(false)
  const [dockerRefreshing, setDockerRefreshing] = useState(false)
  const [dockerStatus, setDockerStatus] = useState<{ available: boolean; image_exists: boolean; message: string } | null>(null)
  const [datasetFilter, setDatasetFilter] = useState('')
  const mountedRef = useRef(true)

  useEffect(() => {
    // StrictMode remount: re-arm on setup or the Connect button spins forever.
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])

  // Probe Docker once on mount so the card (and the Run tab's chip) reflects reality without a manual Refresh.
  useEffect(() => { api.getDockerStatus().then(s => { if (mountedRef.current) setDockerStatus(s) }).catch(() => {}) }, [])

  useEffect(() => {
    api.getHfToken().then(r => {
      if (!mountedRef.current) return
      const t = r.token ?? ''
      if (t.includes('*')) { hfTokenRef.current = null; setHfToken(''); setHfTokenSet(true) }
      else { hfTokenRef.current = t || null; setHfToken(t); setHfTokenSet(!!t) }
    }).catch(() => {})
  }, [])

  async function handleConnect() {
    setConnecting(true); setConnectError('')
    try {
      const result = await api.connectLMStudio(connection.apiUrl, connection.apiKey)
      if (result.status.startsWith('Connection failed')) {
        dispatch({ type: 'SET_CONNECTION', payload: { connected: false, models: [], metadata: {} } })
        throw new Error(result.status)
      }
      dispatch({ type: 'SET_CONNECTION', payload: { connected: true, models: result.choices || [], selectedModel: result.selected || '', metadata: result.metadata || {} } })
      toast({ title: "Connected", description: `Connected to ${connection.apiUrl} · ${result.choices?.length ?? 0} models`, variant: "success" })
    } catch (e) {
      let msg = errorMessage(e, 'Connection failed')
      if (!msg.startsWith('❌') && !msg.startsWith('Connection failed')) msg = '❌ ' + msg
      if (msg.includes('ConnectError') || msg.includes('Failed to fetch') || msg.includes('NetworkError')) msg = '❌ Could not reach provider — check URL and that the server is running'
      setConnectError(msg)
    } finally { if (mountedRef.current) setConnecting(false) }
  }

  async function handleScanDatasets() {
    setDatasetsLoading(true)
    try { const r = await api.scanDatasets(); if (mountedRef.current) setDatasets(r.datasets || []) }
    catch (e) { if (mountedRef.current) setDatasets([]); toast({ title: 'Scan failed', description: errorMessage(e, 'Could not scan'), variant: 'error' }) }
    finally { if (mountedRef.current) setDatasetsLoading(false) }
  }

  // Dataset installs run as server-side jobs (BM-AUD-020b): poll
  // install-status while one is active, then rescan + toast once at the end.
  useEffect(() => {
    api.getInstallStatus().then(s => {
      if (!mountedRef.current) return
      const job = s.active ?? s.jobs?.[0] ?? null
      installJobRef.current = job
      setInstallJob(job)
      if (job && job.finished_at) installTerminalRef.current = job.job_id
    }).catch(() => {})
  }, [])

  useEffect(() => {
    if (!installActive) return
    let stopped = false
    const tick = async () => {
      try {
        const s = await api.getInstallStatus()
        if (stopped || !mountedRef.current) return
        const job = s.active ?? s.jobs?.[0] ?? null
        installJobRef.current = job
        setInstallJob(job)
        const terminal = !!job && job.status !== 'queued' && job.status !== 'running'
        if (terminal && installTerminalRef.current !== job.job_id) {
          installTerminalRef.current = job.job_id
          await handleScanDatasets()
          const failed = job.items?.some(i => i.status === 'failed')
          toast({
            title: job.status === 'cancelled' ? 'Install cancelled' : failed ? 'Install finished with errors' : 'Install complete',
            description: job.message || job.progress || job.status,
            variant: job.status === 'cancelled' || failed ? 'error' : 'success',
          })
        }
      } catch { /* keep polling; the next tick retries */ }
    }
    const id = setInterval(tick, 2000)
    return () => { stopped = true; clearInterval(id) }
    // handleScanDatasets/toast are stable-enough closures for this poll loop
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [installActive, installJob?.job_id])

  async function startInstall(kind: 'single' | 'all', benchmark?: string) {
    try {
      if (kind === 'all') await api.installAllDatasets(hfTokenRef.current ?? hfToken)
      else await api.installDataset(benchmark!, hfTokenRef.current ?? hfToken)
      const s = await api.getInstallStatus()
      const job = s.active ?? s.jobs?.[0] ?? null
      installJobRef.current = job
      setInstallJob(job)
    } catch (e) { toast({ title: 'Install failed', description: errorMessage(e, 'Could not start install'), variant: 'error' }) }
  }

  async function handleCancelInstall() {
    const job = installJobRef.current
    if (!job) return
    try { await api.cancelInstallJob(job.job_id) }
    catch (e) { toast({ title: 'Cancel failed', description: errorMessage(e, 'Could not cancel install'), variant: 'error' }) }
  }

  function onProviderChange(label: string) {
    const p = PROVIDERS.find(x => x.label === label)
    if (!p) return
    dispatch({ type: 'SET_CONNECTION', payload: { apiUrl: p.url, apiKey: p.needsKey ? connection.apiKey : '' } })
  }

  async function handleBuildDocker() {
    setDockerLoading(true)
    try { const r = await api.downloadRuntimes(); toast({ title: 'Docker', description: r.status }); const s = await api.getDockerStatus(); if (mountedRef.current) setDockerStatus(s) }
    catch (e) { toast({ title: 'Docker error', description: errorMessage(e, 'Failed'), variant: 'error' }) }
    finally { if (mountedRef.current) setDockerLoading(false) }
  }
  async function handleRefreshDockerStatus() {
    setDockerRefreshing(true)
    try {
      const s = await api.getDockerStatus()
      if (mountedRef.current) setDockerStatus(s)
    } catch (e) {
      toast({ title: 'Docker status unavailable', description: errorMessage(e, 'Could not reach the Docker status endpoint.'), variant: 'error' })
    } finally {
      if (mountedRef.current) setDockerRefreshing(false)
    }
  }
  async function handleExit() {
    setExitMsg('Shutting down server…')
    try {
      const res = await fetch('/api/shutdown', { method: 'POST' })
      if (res.ok) setExitMsg('Server shut down. You may close this window.')
      else if (res.status === 401) setExitMsg('Unauthorized — shutdown blocked.')
      else setExitMsg(`Shutdown failed: ${res.status} ${await res.text().catch(()=> '')}`)
    } catch { setExitMsg('Shutdown request failed — is the server still running?') }
  }

  const currentProvider = PROVIDERS.find(p => p.url === connection.apiUrl)
  // POST /api/shutdown is refused for non-loopback callers without the admin
  // token, and the UI has no token field: only offer it on the server machine.
  const isLoopback = ['localhost', '127.0.0.1', '::1', '[::1]'].includes(window.location.hostname)
  const filteredDatasets = datasets.filter(d => !datasetFilter.trim() || d.Benchmark.toLowerCase().includes(datasetFilter.toLowerCase()))

  return (
    <div className="space-y-5 max-w-[1680px] w-full">
      {/* hero */}
      <div className="rounded-xl border bg-gradient-to-br from-primary/10 via-secondary/5 to-transparent dark:from-primary/15 dark:via-secondary/10 p-5 flex flex-wrap gap-4 items-start">
        <div className="flex-1 min-w-[260px]">
          <h2 className="text-[18px] font-bold tracking-tight font-display">Connect your model</h2>
          <p className="text-[13px] text-muted-foreground leading-relaxed mt-1 max-w-[560px]">
            Connect to any OpenAI-compatible endpoint — local or cloud.
          </p>
        </div>
        <div className={`shrink-0 rounded-xl border px-4 py-3 min-w-[220px] ${connection.connected ? 'bg-emerald-50 border-emerald-200 dark:bg-emerald-950/30 dark:border-emerald-900' : 'bg-card border-border'}`}>
          <div className="flex items-center gap-2">
            <span className={`w-2 h-2 rounded-full ${connection.connected ? 'bg-emerald-500 animate-pulse' : 'bg-zinc-400'}`} />
            <span className={`text-sm font-semibold ${connection.connected ? 'text-emerald-700 dark:text-emerald-300' : 'text-foreground'}`}>{connection.connected ? 'Connected' : 'Not connected'}</span>
            <span className="ml-auto text-[11px] font-mono px-1.5 py-0.5 rounded bg-black/5 dark:bg-white/10 border border-black/10 dark:border-white/10">{currentProvider?.label ?? 'Custom'}</span>
          </div>
          <div className="text-xs font-mono text-muted-foreground truncate mt-1.5">{connection.apiUrl}</div>
          {connection.connected && <div className="text-xs text-muted-foreground mt-1">{connection.models.length} models · {connection.selectedModel ? `selected: ${connection.selectedModel.slice(0,28)}` : 'no selection'}</div>}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-[1.15fr_0.85fr] gap-5">
        <Card>
          <CardHeader>
            <CardTitle>Provider & credentials</CardTitle>
            <CardDescription>Choose a preset or paste a custom OpenAI-compatible base URL (must end with <span className="font-mono">/v1</span>).</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
              {PROVIDERS.map(p => {
                const active = currentProvider?.label === p.label
                return (
                  <button
                    key={p.label}
                    onClick={() => onProviderChange(p.label)}
                    className={`text-left rounded-lg border px-3 py-2.5 transition-colors ${active ? 'bg-primary text-white border-primary shadow-sm' : 'bg-card hover:bg-muted border-border hover:border-[var(--border-strong)]'}`}
                  >
                    <div className={`text-xs font-semibold leading-none ${active ? 'text-white' : 'text-foreground'}`}>{p.label}</div>
                    <div className={`text-[11px] leading-none mt-1 font-mono ${active ? 'text-white/80' : 'text-muted-foreground'}`}>{p.desc}</div>
                  </button>
                )
              })}
            </div>

            <div className="space-y-3 pt-1">
              <div className="space-y-1.5">
                <label htmlFor="api-url" className="text-xs font-semibold tracking-wide uppercase text-muted-foreground">Base URL<Hint text={<>LM Studio default is <code className="font-mono">http://127.0.0.1:1234/v1</code> · Ollama <code className="font-mono">http://127.0.0.1:11434/v1</code></>} /></label>
                <Input id="api-url" value={connection.apiUrl} onChange={e => dispatch({ type: 'SET_CONNECTION', payload: { apiUrl: e.target.value } })} placeholder="http://127.0.0.1:1234/v1" className="font-mono text-[13px]" />
              </div>
              <div className="space-y-1.5">
                <label htmlFor="api-key" className="text-xs font-semibold tracking-wide uppercase text-muted-foreground">API key <span className="normal-case font-normal text-muted-foreground/70">(only for cloud providers)</span></label>
                <Input id="api-key" type="password" value={connection.apiKey} onChange={e => dispatch({ type: 'SET_CONNECTION', payload: { apiKey: e.target.value } })} placeholder="sk-…  (leave empty for local)" className="font-mono text-[13px]" />
              </div>
              <div className="space-y-1.5">
                <label htmlFor="hf-token" className="text-xs font-semibold tracking-wide uppercase text-muted-foreground flex items-center gap-2">
                  Hugging Face token <span className="normal-case font-normal text-muted-foreground/70">for gated datasets</span>
                  {hfTokenSet && <span className="text-[11px] px-1.5 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 dark:bg-emerald-950/30 dark:text-emerald-300 dark:border-emerald-800">✓ Saved</span>}
                </label>
                <Input
                  id="hf-token" type="password" value={hfToken}
                  placeholder={hfTokenSet ? 'Saved — type to replace' : 'hf_…'}
                  onChange={e => setHfToken(e.target.value)}
                  onBlur={() => {
                    const v = hfToken
                    if (v === (hfTokenRef.current ?? '') || v.includes('*')) return
                    hfTokenRef.current = v || null; setHfTokenSet(!!v)
                    api.setHfToken(v).catch(()=>{})
                  }}
                  className="font-mono text-[13px]"
                />
              </div>

              <div className="flex items-center gap-3 pt-1">
                <Button onClick={handleConnect} loading={connecting} loadingText="Connecting…" size="lg" className="min-w-[132px]">
                  {connection.connected ? 'Reconnect' : 'Connect'}
                </Button>
                {connection.connected && !connectError && <span className="text-xs text-emerald-600 dark:text-emerald-400 font-medium">✓ Connected — {connection.models.length} models</span>}
                {connectError && <span className="text-xs px-3 py-2 rounded-lg bg-red-50 text-red-700 border border-red-200 dark:bg-red-950/30 dark:text-red-300 dark:border-red-900 max-w-[360px] leading-relaxed">{connectError}</span>}
                {!connection.connected && !connectError && !connecting && <span className="text-xs text-muted-foreground">Pick a provider above, then Connect.</span>}
              </div>
            </div>
          </CardContent>
        </Card>

        <div className="space-y-5">
          <Card>
            <CardHeader>
              <CardTitle>Loaded models</CardTitle>
              <CardDescription>{connection.connected ? `${connection.models.length} models on this endpoint` : 'Connect to see models.'}</CardDescription>
            </CardHeader>
            <CardContent>
              {connection.connected && connection.models.length > 0 ? (
                <div className="rounded-lg border divide-y max-h-[220px] overflow-auto">
                  {connection.models.map((m: string, i: number) => {
                    const id = m
                    const active = connection.selectedModel === id
                    const meta = connection.metadata[id]
                    const quant = api.modelQuantization(meta)
                    return (
                      <div key={i} className={`flex items-center gap-2 px-3 py-2 text-xs font-mono ${active ? 'bg-primary/10 text-primary' : 'hover:bg-muted/60'}`}>
                        <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${active ? 'bg-primary' : 'bg-muted-foreground/40'}`} />
                        <span className="truncate">{id}</span>
                        {quant && <Badge variant="outline" className={`font-mono text-[10px] ${active ? '' : 'ml-auto'}`} title={`Quantization: ${quant}`}>{quant}</Badge>}
                        {active && <Badge variant="soft" className="ml-auto text-[10px]">Selected</Badge>}
                      </div>
                    )
                  })}
                </div>
              ) : (
                <div className="rounded-lg border border-dashed p-6 text-center">
                  <div className="text-sm font-medium">No models yet</div>
                  <div className="text-xs text-muted-foreground mt-1">Connect to LM Studio/Ollama. For LM Studio, load a model first — then click Connect.</div>
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Docker sandbox<Hint text={<>Required for 6 code benchmarks: HumanEval, HumanEval+, BigCodeBench ×2, LiveCodeBench, Aider Polyglot — plus LiveBench coding questions (skipped without it). Image is <code className="font-mono">benchmax-sandbox</code>. Build runs in the background — the image state above refreshes automatically. 6 languages inside: Python 3.11, Node 22, GCC, Java 17, Go 1.22, Rust 1.75 — isolated with <code className="font-mono">--cap-drop ALL --network none</code> (Aider Polyglot runs offline by default; only the 3 Rust samples that need crates.io get network, host pinned to loopback).</>} /></CardTitle>
              <CardDescription>Needed for the code benchmarks.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="flex items-center gap-2 flex-wrap">
                {dockerStatus ? (
                  <Badge variant={dockerStatus.image_exists ? 'success' : dockerStatus.available ? 'warning' : 'danger'}>
                    {dockerStatus.image_exists ? '● Image ready' : dockerStatus.available ? '○ Docker available — image not built' : '✕ Docker unavailable'}
                  </Badge>
                ) : (
                  <Badge variant="outline">Unknown — click Refresh</Badge>
                )}
                <span className="text-xs text-muted-foreground">{dockerStatus?.message ?? ''}</span>
              </div>
              <div className="flex gap-2">
                <Button variant="outline" size="sm" onClick={handleRefreshDockerStatus} loading={dockerRefreshing} loadingText="Checking…">Refresh</Button>
                <Button variant="soft" size="sm" onClick={handleBuildDocker} loading={dockerLoading} loadingText="Building…" disabled={!!dockerStatus?.image_exists}>
                  {dockerStatus?.image_exists ? 'Image ready' : 'Build image'}
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      </div>

      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle>Datasets<Hint text="Scan to see install status for all 39 benchmarks. NIAHS and RULER share the corpus file. Filter and install per-benchmark or all at once." /></CardTitle>
              <CardDescription>Scan to see install status, then install per-benchmark or all at once.</CardDescription>
            </div>
            <div className="flex gap-2">
              <Button variant="outline" size="sm" onClick={handleScanDatasets} loading={datasetsLoading} loadingText="Scanning…">Scan</Button>
              <Button size="sm" onClick={() => startInstall('all')} loading={installActive} loadingText="Installing…">Install all missing</Button>
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          <Input placeholder="Filter by benchmark name…" value={datasetFilter} onChange={e => setDatasetFilter(e.target.value)} className="max-w-[320px]" />
          {installActive && installJob && (
            <div className="flex flex-wrap items-center gap-3 rounded-lg border px-3 py-2 text-sm" role="status">
              <span className="font-medium">Installing datasets…</span>
              <span className="text-muted-foreground">{installJob.progress || installJob.status}</span>
              <span className="text-muted-foreground">
                {installJob.items?.filter(i => i.status === 'installed').length ?? 0}/{installJob.benchmarks.length} done
              </span>
              <Button variant="outline" size="xs" onClick={handleCancelInstall}>Cancel</Button>
            </div>
          )}
          {filteredDatasets.length > 0 ? (
            <div className="overflow-auto rounded-lg border">
              <table className="w-full text-sm">
                <thead className="bg-muted/70 text-[11px] tracking-widest uppercase text-muted-foreground">
                  <tr className="border-b">
                    <th className="text-left px-3 py-2.5 font-semibold">Benchmark</th>
                    <th className="text-left px-3 py-2.5 font-semibold hidden sm:table-cell">Category</th>
                    <th className="text-left px-3 py-2.5 font-semibold">Status</th>
                    <th className="text-left px-3 py-2.5 font-semibold hidden md:table-cell">Samples</th>
                    <th className="text-right px-3 py-2.5 font-semibold">Size</th>
                    <th className="text-center px-3 py-2.5 font-semibold">Docker</th>
                    <th className="text-center px-3 py-2.5 font-semibold">Vision</th>
                    <th className="text-left px-3 py-2.5 font-semibold">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {filteredDatasets.map((d, i) => (
                    <tr key={i} className="hover:bg-muted/40">
                      <td className="px-3 py-2.5 font-medium text-[13px]">{d.Benchmark}</td>
                      <td className="px-3 py-2.5 hidden sm:table-cell"><Badge variant="outline" className="text-[11px]">{d.Category || '—'}</Badge></td>
                      <td className="px-3 py-2.5">
                        <Badge variant={d.Installed === '✅' ? 'success' : 'danger'} className="font-mono text-[11px]">
                          {d.Installed === '✅' ? 'Installed' : 'Missing'}
                        </Badge>
                      </td>
                      <td className="px-3 py-2.5 font-mono text-xs text-muted-foreground hidden md:table-cell">{d.Samples}</td>
                      <td className="px-3 py-2.5 font-mono text-xs text-muted-foreground text-right whitespace-nowrap">{d.Size || '—'}</td>
                      <td className="px-3 py-2.5 text-center text-xs">{d.Docker ? '🐳' : '—'}</td>
                      <td className="px-3 py-2.5 text-center text-xs" title="Requires a vision-capable model">{d.Vision ? '👁' : '—'}</td>
                      <td className="px-3 py-2.5">
                        {d.Installed === '✅' ? (
                          <span className="inline-flex items-center gap-1.5 text-xs text-emerald-700 dark:text-emerald-400 font-medium" title="Installed">
                            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M20 6 9 17l-5-5"/></svg>
                            Installed
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1.5">
                            <Button
                              variant="soft"
                              size="xs"
                              loading={installActive && installJob.benchmarks.includes(d.Benchmark)}
                              loadingText="Installing…"
                              disabled={installActive}
                              onClick={() => startInstall('single', d.Benchmark)}
                            >
                              Install
                            </Button>
                            {installActive && installJob.benchmarks.includes(d.Benchmark) && installJob.progress && (
                              <span className="text-xs text-muted-foreground">{installJob.progress}</span>
                            )}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="rounded-lg border border-dashed p-8 text-center">
              {datasetsLoading ? (
                <LoadingState label="Scanning datasets…" className="justify-center text-sm" />
              ) : (
                <div className="text-sm font-medium">No datasets scanned yet</div>
              )}
              <div className="text-xs text-muted-foreground mt-1">Click <span className="font-mono">Scan</span> to check which of the 39 benchmark datasets are present on disk.</div>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Server</CardTitle>
          <CardDescription>
            {isLoopback
              ? 'Shutdown is token-protected. The token is printed in the server logs at startup.'
              : 'Shutdown is only available from the server machine (localhost).'}
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-wrap items-center gap-3">
          {isLoopback && <Button variant="destructive" size="sm" onClick={() => setShowExitConfirm(true)}>Shut down server</Button>}
          {exitMsg && <span className="text-xs px-3 py-2 rounded-lg border bg-muted text-muted-foreground max-w-[560px]">{exitMsg}</span>}

          <ConfirmDialog open={showExitConfirm} onOpenChange={setShowExitConfirm} title="Shut down server?" description="This stops BenchMax. Any running benchmark will be interrupted. You will need to restart it manually." onConfirm={handleExit} />
        </CardContent>
      </Card>
    </div>
  )
}
