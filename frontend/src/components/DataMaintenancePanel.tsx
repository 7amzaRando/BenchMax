import { useState, type ReactNode } from 'react'
import {
  getMaintenanceOverview,
  runMaintenance,
  type MaintenanceOverview,
  type MaintenanceResult,
} from '@/lib/api'
import { useToast } from '@/components/ui/toast-provider'
import { Button } from '@/components/ui/button'

type ActionKey = 'vacuum' | 'prune_exports' | 'prune_backups' | 'hf_prune' | 'looplab_cleanup'
type Section = Record<string, unknown>

const UNKNOWN = 'Not reported'
const inputCls = 'h-8 w-20 rounded-lg border border-border bg-card px-2 text-xs focus:outline-none focus:ring-2 focus:ring-[var(--primary)]/40'

function asSection(value: unknown): Section {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Section : {}
}

function asList(value: unknown): unknown[] {
  return Array.isArray(value) ? value : []
}

function num(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function fmtBytes(value: unknown): string {
  const n = num(value)
  if (n === null) return UNKNOWN
  if (n === 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  const i = Math.min(units.length - 1, Math.floor(Math.log(Math.abs(n)) / Math.log(1024)))
  const scaled = n / 1024 ** i
  const text = scaled.toFixed(scaled >= 100 || i === 0 ? 0 : 1).replace(/\.0$/, '')
  return `${text} ${units[i]}`
}

function fmtCount(value: unknown): string {
  const n = num(value)
  return n === null ? UNKNOWN : n.toLocaleString()
}

function fmtDate(value: unknown): string {
  if (typeof value !== 'string' || !value) return UNKNOWN
  const d = new Date(value)
  return Number.isNaN(d.getTime()) ? UNKNOWN : d.toLocaleString()
}

function sectionError(value: unknown): string | null {
  const err = asSection(value).error
  return typeof err === 'string' && err.trim() ? err : null
}

function Metric({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 py-0.5">
      <span className="text-[11px] text-muted-foreground">{label}</span>
      <span className="font-mono text-[11px] text-foreground">{value}</span>
    </div>
  )
}

function OverviewGroup({ title, error, children }: { title: string; error: string | null; children: ReactNode }) {
  return (
    <div className="rounded-lg border border-border bg-card/60 p-3">
      <h4 className="text-[11px] font-semibold uppercase tracking-wider text-foreground">{title}</h4>
      {error ? (
        <p role="note" className="mt-1.5 text-[11px] leading-relaxed text-amber-700 dark:text-amber-400">
          Unavailable — {error}
        </p>
      ) : (
        <div className="mt-1.5">{children}</div>
      )}
    </div>
  )
}

function OverviewSummary({ data }: { data: MaintenanceOverview }) {
  const db = asSection(data.database)
  const backups = asSection(data.backups)
  const exports = asSection(data.exports)
  const logs = asSection(data.logs)
  const lab = asSection(data.looplab)
  const hf = asSection(data.hf_cache)
  const backupItems = asList(backups.items ?? backups.backups)

  return (
    <div className="rounded-lg border border-border bg-muted/30 p-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-xs font-semibold">Storage overview</h3>
        <span className="text-[10px] text-muted-foreground">Snapshot: {fmtDate(data.generated_at)}</span>
      </div>
      <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        <OverviewGroup title="Database" error={sectionError(data.database)}>
          <Metric label="File size" value={fmtBytes(db.size_bytes)} />
          <Metric label="Reclaimable space" value={fmtBytes(db.reclaimable_bytes)} />
          <Metric label="Runs / results" value={`${fmtCount(db.run_rows)} / ${fmtCount(db.result_rows)}`} />
          <Metric label="Telemetry rows" value={fmtCount(db.telemetry_rows)} />
        </OverviewGroup>
        <OverviewGroup title="Backups" error={sectionError(data.backups)}>
          <Metric label="Snapshots" value={sectionError(data.backups) ? UNKNOWN : backupItems.length.toLocaleString()} />
          <Metric label="Total size" value={fmtBytes(backups.total_bytes)} />
        </OverviewGroup>
        <OverviewGroup title="Exports" error={sectionError(data.exports)}>
          <Metric label="Files" value={fmtCount(exports.count)} />
          <Metric label="Total size" value={fmtBytes(exports.total_bytes)} />
          <Metric label="Newest" value={fmtDate(exports.newest)} />
        </OverviewGroup>
        <OverviewGroup title="Logs" error={sectionError(data.logs)}>
          <Metric label="Files" value={fmtCount(logs.count)} />
          <Metric label="Total size" value={fmtBytes(logs.total_bytes)} />
        </OverviewGroup>
        <OverviewGroup title="Loop Lab" error={sectionError(data.looplab)}>
          <Metric label="Total size" value={fmtBytes(lab.total_bytes ?? lab.size_bytes)} />
          <Metric label="Files" value={fmtCount(lab.file_count)} />
          <Metric label="DB traces / proxy streams" value={`${fmtCount(lab.db_traces)} / ${fmtCount(lab.proxy_recordings)}`} />
          <Metric label="Human labels" value={fmtCount(lab.human_labels)} />
        </OverviewGroup>
        <OverviewGroup title="HuggingFace cache" error={sectionError(data.hf_cache)}>
          <Metric label="Present" value={hf.exists === undefined ? UNKNOWN : hf.exists === true ? 'Yes' : 'No'} />
          <Metric label="Total size" value={fmtBytes(hf.size_bytes)} />
          <Metric label="Incomplete downloads" value={`${fmtCount(hf.incomplete_count)} files / ${fmtBytes(hf.incomplete_bytes)}`} />
        </OverviewGroup>
      </div>
    </div>
  )
}

const RESULT_LABELS: Record<string, string> = {
  status: 'Status',
  reason: 'Reason',
  dry_run: 'Mode',
  kept: 'Kept',
  removed: 'Removed',
  candidates: 'Candidates',
  freed_bytes: 'Freed space',
  before_bytes: 'Size before',
  after_bytes: 'Size after',
  revisions_deleted: 'Revisions removed',
  incomplete_deleted: 'Incomplete files removed',
  saved: 'CLI reported savings',
  saved_bytes: 'Savings in bytes',
  nothing_to_prune: 'Nothing to prune',
  duration_s: 'Duration',
  returncode: 'Exit code',
  error: 'Error',
  argv: 'Command',
  path: 'Path',
}
const RESULT_ORDER = [
  'status', 'reason', 'dry_run', 'kept', 'removed', 'candidates',
  'freed_bytes', 'before_bytes', 'after_bytes', 'revisions_deleted',
  'incomplete_deleted', 'saved', 'saved_bytes', 'nothing_to_prune',
  'duration_s', 'returncode', 'error', 'argv', 'path',
]
const HIDDEN_KEYS = new Set(['output'])

function humanize(key: string): string {
  return key.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
}

function resultValue(key: string, value: unknown): string {
  if (key === 'dry_run') return value === true ? 'Preview only — no changes made' : 'Applied'
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (key === 'argv' && Array.isArray(value)) return value.map(String).join(' ')
  if (typeof value === 'number') {
    if (key.toLowerCase().includes('bytes')) return fmtBytes(value)
    if (key === 'duration_s') return `${value.toFixed(2)} s`
    return value.toLocaleString()
  }
  if (Array.isArray(value)) return `${value.length}`
  if (value === null || value === undefined || value === '') return '—'
  return String(value)
}

function entryNames(value: unknown): string[] {
  return asList(value)
    .map(item => (typeof item === 'string' ? item : asSection(item).name))
    .filter((name): name is string => typeof name === 'string' && name.length > 0)
}

function ResultView({ result }: { result: MaintenanceResult }) {
  const keys = [
    ...RESULT_ORDER.filter(k => Object.prototype.hasOwnProperty.call(result, k)),
    ...Object.keys(result).filter(k => !RESULT_ORDER.includes(k) && !HIDDEN_KEYS.has(k)),
  ]
  const names = [...entryNames(result.removed), ...entryNames(result.candidates)]
  const output = typeof result.output === 'string' ? result.output.trim() : ''

  return (
    <div className="rounded-lg border border-border bg-card p-3">
      <span className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">Result</span>
      {result.status === 'unavailable' && (
        <p role="alert" className="mt-1.5 rounded border border-amber-300 bg-amber-50 p-2 text-[11px] text-amber-800 dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-300">
          Unavailable — {result.reason || 'The required tool is not installed on the server.'}
        </p>
      )}
      <ul className="mt-1.5 space-y-0.5">
        {keys.map(key => (
          <li key={key} className="text-[11px] leading-relaxed">
            <span className="text-muted-foreground">{RESULT_LABELS[key] || humanize(key)}:</span>{' '}
            <span className="font-mono text-foreground">{resultValue(key, result[key])}</span>
          </li>
        ))}
      </ul>
      {names.length > 0 && (
        <div className="mt-2 text-[11px]">
          <span className="text-muted-foreground">File details ({names.length}):</span>
          <ul className="mt-1 max-h-28 space-y-0.5 overflow-auto rounded border border-border bg-muted/30 p-2 font-mono text-[10px]">
            {names.slice(0, 12).map((name, i) => <li key={`${name}-${i}`} className="break-all">{name}</li>)}
            {names.length > 12 && <li className="text-muted-foreground">…and {names.length - 12} more</li>}
          </ul>
        </div>
      )}
      {output && (
        <div className="mt-2">
          <span className="text-[10px] text-muted-foreground">CLI output (tail):</span>
          <pre className="mt-1 max-h-32 overflow-auto rounded border border-border bg-muted/40 p-2 font-mono text-[10px] whitespace-pre-wrap">{output}</pre>
        </div>
      )}
    </div>
  )
}

function ActionCard({ title, description, warning, children, result, error }: {
  title: string
  description: string
  warning?: string
  children: ReactNode
  result?: MaintenanceResult
  error?: string | null
}) {
  return (
    <div className="rounded-lg border border-border bg-muted/20 p-4">
      <h3 className="text-xs font-semibold">{title}</h3>
      <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">{description}</p>
      {warning && <p className="mt-1 text-[11px] leading-relaxed text-amber-700 dark:text-amber-400">{warning}</p>}
      <div className="mt-3">{children}</div>
      {error && <p role="alert" className="mt-2 text-[11px] text-red-600 dark:text-red-400">Failed: {error}</p>}
      {result && <div className="mt-3"><ResultView result={result} /></div>}
    </div>
  )
}

export default function DataMaintenancePanel() {
  const { toast } = useToast()

  const [overview, setOverview] = useState<MaintenanceOverview | null>(null)
  const [overviewLoading, setOverviewLoading] = useState(false)
  const [overviewError, setOverviewError] = useState<string | null>(null)

  const [busy, setBusy] = useState<ActionKey | null>(null)
  const [previewed, setPreviewed] = useState<Partial<Record<ActionKey, boolean>>>({})
  const [results, setResults] = useState<Partial<Record<ActionKey, MaintenanceResult>>>({})
  const [errors, setErrors] = useState<Partial<Record<ActionKey, string>>>({})
  const [keepExports, setKeepExports] = useState(50)
  const [keepBackups, setKeepBackups] = useState(1)

  const errText = (e: unknown) => e instanceof Error ? e.message : String(e)

  const loadOverview = async () => {
    setOverviewLoading(true)
    setOverviewError(null)
    try {
      setOverview(await getMaintenanceOverview())
    } catch (e) {
      const msg = errText(e)
      setOverviewError(msg)
      toast({ title: 'Could not load storage overview', description: msg, variant: 'error' })
    } finally {
      setOverviewLoading(false)
    }
  }

  const resetPreview = (action: ActionKey) => {
    setPreviewed(prev => ({ ...prev, [action]: false }))
    setResults(prev => {
      const next = { ...prev }
      delete next[action]
      return next
    })
  }

  const execute = async (
    action: ActionKey,
    opts: Parameters<typeof runMaintenance>[1],
    preview: boolean,
    successTitle: string,
  ) => {
    if (busy !== null) return
    setBusy(action)
    setErrors(prev => ({ ...prev, [action]: undefined }))
    try {
      const result = await runMaintenance(action, opts)
      setResults(prev => ({ ...prev, [action]: result }))
      setPreviewed(prev => ({ ...prev, [action]: preview }))
      if (result.status === 'unavailable' || result.status === 'error') {
        const detail = typeof result.reason === 'string' && result.reason
          ? result.reason
          : typeof result.error === 'string' && result.error
            ? result.error
            : typeof result.status === 'string' ? result.status : 'See the result below.'
        toast({ title: 'Action could not run', description: detail, variant: 'warning' })
      } else if (preview) {
        toast({ title: successTitle, description: 'Preview only — nothing was changed.', variant: 'success' })
      } else {
        const freed = typeof result.freed_bytes === 'number' ? ` Freed ${fmtBytes(result.freed_bytes)}.` : ''
        toast({ title: successTitle, description: `${result.reason || 'Done.'}${freed}`, variant: 'success' })
      }
    } catch (e) {
      const msg = errText(e)
      setErrors(prev => ({ ...prev, [action]: msg }))
      toast({ title: 'Maintenance action failed', description: `${successTitle}: ${msg}`, variant: 'error' })
    } finally {
      setBusy(null)
    }
  }

  // Safety invariant: a destructive call is only reachable through a Confirm
  // button that was unlocked by a preview in this same mounted session. The
  // handler also checks, so a stale/programmatic click can never slip through.
  const confirmAllowed = (action: ActionKey): boolean => {
    if (previewed[action]) return true
    toast({
      title: 'Preview required',
      description: 'Run a preview for this action before confirming it.',
      variant: 'error',
    })
    return false
  }

  const disabled = busy !== null
  const keepNumber = (raw: string, fallback: number) => Math.max(1, Math.min(1000, Number.parseInt(raw, 10) || fallback))

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="outline"
          size="sm"
          onClick={() => void loadOverview()}
          disabled={overviewLoading || disabled}
        >
          {overviewLoading ? 'Loading overview…' : overview ? 'Refresh' : 'Load storage overview'}
        </Button>
        <span className="text-[11px] text-muted-foreground">
          Read-only. Nothing is scanned or changed until you load the overview or preview an action.
        </span>
      </div>

      {overviewError && (
        <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-400">
          Could not load the overview: {overviewError}
        </p>
      )}
      {overview && <OverviewSummary data={overview} />}

      <div className="grid gap-3 sm:grid-cols-2">
        <ActionCard
          title="Reclaim database space"
          description="Run SQLite VACUUM to compact the results database. No runs or results are deleted. Refused while a benchmark is running."
          result={results.vacuum}
          error={errors.vacuum}
        >
          <Button variant="outline" size="sm" disabled={disabled} aria-label="Reclaim database space"
            onClick={() => void execute('vacuum', { confirm: true }, false, 'Database compacted')}>
            Reclaim database space
          </Button>
        </ActionCard>

        <ActionCard
          title="Prune old exports"
          description="Remove generated export files beyond a keep limit, newest first. Hand-made files and backups are never touched."
          result={results.prune_exports}
          error={errors.prune_exports}
        >
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-[11px] text-muted-foreground" htmlFor="keep-exports">Keep newest exports</label>
            <input id="keep-exports" type="number" min={1} max={1000} className={inputCls}
              value={keepExports} disabled={disabled}
              onChange={e => { setKeepExports(keepNumber(e.target.value, 50)); resetPreview('prune_exports') }} />
            <Button variant="outline" size="sm" disabled={disabled} aria-label="Preview prune exports"
              onClick={() => void execute('prune_exports', { keep: keepExports, confirm: false }, true, 'Export cleanup preview ready')}>
              Preview
            </Button>
            <Button variant="destructive" size="sm" aria-label="Confirm prune exports"
              disabled={disabled || !previewed.prune_exports}
              onClick={() => { if (confirmAllowed('prune_exports')) void execute('prune_exports', { keep: keepExports, confirm: true }, false, 'Old exports removed') }}>
              Confirm
            </Button>
          </div>
        </ActionCard>

        <ActionCard
          title="Prune old backups"
          description="Keep only the newest database backup snapshots and delete the rest. The live database and its sidecars are never removed."
          warning="Warning: deleted backups are forensic snapshots — this cannot be undone."
          result={results.prune_backups}
          error={errors.prune_backups}
        >
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-[11px] text-muted-foreground" htmlFor="keep-backups">Keep newest backups</label>
            <input id="keep-backups" type="number" min={1} max={1000} className={inputCls}
              value={keepBackups} disabled={disabled}
              onChange={e => { setKeepBackups(keepNumber(e.target.value, 1)); resetPreview('prune_backups') }} />
            <Button variant="outline" size="sm" disabled={disabled} aria-label="Preview prune backups"
              onClick={() => void execute('prune_backups', { keep: keepBackups, confirm: false }, true, 'Backup cleanup preview ready')}>
              Preview
            </Button>
            <Button variant="destructive" size="sm" aria-label="Confirm prune backups"
              disabled={disabled || !previewed.prune_backups}
              onClick={() => { if (confirmAllowed('prune_backups')) void execute('prune_backups', { keep: keepBackups, confirm: true }, false, 'Old backups removed') }}>
              Confirm
            </Button>
          </div>
        </ActionCard>

        <ActionCard
          title="Prune HuggingFace cache"
          description="Run the HuggingFace CLI's cache prune to drop unused model revisions and incomplete downloads."
          result={results.hf_prune}
          error={errors.hf_prune}
        >
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" disabled={disabled} aria-label="Preview HF cache prune"
              onClick={() => void execute('hf_prune', { dry_run: true }, true, 'HuggingFace cache preview ready')}>
              Preview
            </Button>
            <Button variant="destructive" size="sm" aria-label="Confirm HF cache prune"
              disabled={disabled || !previewed.hf_prune}
              onClick={() => { if (confirmAllowed('hf_prune')) void execute('hf_prune', { dry_run: false, confirm: true }, false, 'HuggingFace cache pruned') }}>
              Confirm
            </Button>
          </div>
        </ActionCard>

        <ActionCard
          title="Clean Loop Lab recordings"
          description="Remove duplicate proxy recordings that are already stored as exact-stream database traces."
          warning="Only recordings whose filename can be safely matched to a db-<id> trace are removed; unmatched capture streams are left alone. Labels, features and reports are never deleted."
          result={results.looplab_cleanup}
          error={errors.looplab_cleanup}
        >
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" disabled={disabled} aria-label="Preview Loop Lab cleanup"
              onClick={() => void execute('looplab_cleanup', { dry_run: true }, true, 'Loop Lab cleanup preview ready')}>
              Preview
            </Button>
            <Button variant="destructive" size="sm" aria-label="Confirm Loop Lab cleanup"
              disabled={disabled || !previewed.looplab_cleanup}
              onClick={() => { if (confirmAllowed('looplab_cleanup')) void execute('looplab_cleanup', { dry_run: false, confirm: true }, false, 'Loop Lab recordings cleaned') }}>
              Confirm
            </Button>
          </div>
        </ActionCard>
      </div>
    </div>
  )
}
