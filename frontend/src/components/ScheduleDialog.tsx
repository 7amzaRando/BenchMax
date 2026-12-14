import { useEffect, useState } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { useToast } from '@/components/ui/toast-provider'
import { LoadingState } from '@/components/ui/loading-state'
import * as api from '@/lib/api'

const CRON_PRESETS = [
  { label: 'Every 15 minutes', value: '*/15 * * * *' },
  { label: 'Hourly', value: '0 * * * *' },
  { label: 'Daily at 09:00', value: '0 9 * * *' },
  { label: 'Weekdays at 09:00', value: '0 9 * * 1-5' },
  { label: 'Mondays at 08:30', value: '30 8 * * 0' },
]

/**
 * Schedule dialog for the Run tab's composed plan. A single schedule targets
 * one model + one benchmark, so an M×N plan creates M×N schedules sharing the
 * same cron expression and run parameters.
 */
export default function ScheduleDialog({
  open, onOpenChange, models, benchmarks, params,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  models: string[]
  benchmarks: string[]
  params: Record<string, unknown>
}) {
  const { toast } = useToast()
  const [schedules, setSchedules] = useState<api.ScheduleEntry[]>([])
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [cron, setCron] = useState('0 9 * * *')
  const [tz, setTz] = useState('UTC')
  const [name, setName] = useState('')
  const [error, setError] = useState('')

  async function reload() {
    setLoading(true)
    setError('')
    try {
      const d = await api.listSchedules()
      setSchedules(d.schedules ?? [])
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  // Load only after the user explicitly opens the dialog. A mount-time call
  // would break mocked component tests and poll the server needlessly.
  useEffect(() => { if (open) void reload() }, [open])

  async function create() {
    if (!models.length || !benchmarks.length) return
    setBusy(true)
    setError('')
    try {
      let made = 0
      for (const model of models) {
        for (const benchmark of benchmarks) {
          await api.createSchedule({
            name: models.length * benchmarks.length > 1
              ? `${name || 'Scheduled run'} — ${model} / ${benchmark}`
              : name || null,
            model, benchmark, cron, tz, params,
          })
          made += 1
        }
      }
      toast({ title: `Scheduled ${made} run${made === 1 ? '' : 's'}`, variant: 'success' })
      setName('')
      await reload()
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      setError(msg)
      toast({ title: 'Could not schedule', description: msg, variant: 'error' })
    } finally {
      setBusy(false)
    }
  }

  async function runNow(id: number) {
    setBusy(true)
    try {
      const d = await api.runScheduleNow(id)
      toast({
        title: d.run_id ? `Started run #${d.run_id}` : 'Run queued',
        description: d.message,
        variant: 'success',
      })
      await reload()
    } catch (e) {
      toast({ title: 'Could not start schedule', description: e instanceof Error ? e.message : String(e), variant: 'error' })
    } finally {
      setBusy(false)
    }
  }

  async function toggle(id: number, enabled: boolean) {
    try {
      await api.updateSchedule(id, { enabled: !enabled })
      await reload()
    } catch (e) {
      toast({ title: 'Could not update schedule', description: e instanceof Error ? e.message : String(e), variant: 'error' })
    }
  }

  async function remove(id: number) {
    try {
      await api.deleteSchedule(id)
      await reload()
    } catch (e) {
      toast({ title: 'Could not delete schedule', description: e instanceof Error ? e.message : String(e), variant: 'error' })
    }
  }

  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-40 bg-black/60" />
        <DialogPrimitive.Content className="fixed left-1/2 top-1/2 z-50 w-[min(760px,94vw)] -translate-x-1/2 -translate-y-1/2 max-h-[88vh] overflow-auto rounded-xl border bg-card p-6 shadow-2xl">
          <DialogPrimitive.Title className="text-base font-semibold">Scheduled runs</DialogPrimitive.Title>
          <DialogPrimitive.Description className="mt-1 text-xs text-muted-foreground">
            Recurring runs are queued like any other run — they never overlap an active benchmark.
            API keys are not stored; schedules use the locally connected provider.
          </DialogPrimitive.Description>

          <div className="mt-5 rounded-lg border border-border p-4 space-y-3">
            <div className="text-xs font-semibold">
              New schedule — {models.length} model{models.length === 1 ? '' : 's'} × {benchmarks.length} benchmark{benchmarks.length === 1 ? '' : 's'}
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="space-y-1">
                <span className="text-xs text-muted-foreground">Name (optional)</span>
                <Input value={name} onChange={e => setName(e.target.value)} placeholder="Nightly quick test" />
              </label>
              <label className="space-y-1">
                <span className="text-xs text-muted-foreground">Time zone</span>
                <Input value={tz} onChange={e => setTz(e.target.value)} placeholder="UTC or America/New_York" />
              </label>
            </div>
            <label className="block space-y-1">
              <span className="text-xs text-muted-foreground">Cron expression (minute hour day month weekday)</span>
              <Input value={cron} onChange={e => setCron(e.target.value)} className="font-mono" placeholder="0 9 * * 1-5" />
            </label>
            <div className="flex flex-wrap gap-1.5">
              {CRON_PRESETS.map(p => (
                <Button key={p.value} type="button" size="xs" variant={cron === p.value ? 'primary' : 'outline'}
                  onClick={() => setCron(p.value)}>{p.label}</Button>
              ))}
            </div>
            <div className="flex items-center gap-3">
              <Button size="sm" loading={busy} loadingText="Working…" disabled={!models.length || !benchmarks.length} onClick={() => void create()}>
                Create schedule
              </Button>
              <span className="text-[11px] text-muted-foreground">One schedule per model × benchmark pair.</span>
            </div>
          </div>

          {error && <p role="alert" className="mt-3 text-xs text-red-600 dark:text-red-400">{error}</p>}

          <div className="mt-5">
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-semibold">Existing schedules ({schedules.length})</h3>
              <Button size="xs" variant="outline" onClick={() => void reload()} loading={loading} loadingText="Loading…">
                Refresh
              </Button>
            </div>
            {schedules.length === 0 && loading ? (
              <LoadingState label="Loading schedules…" className="mt-3 justify-center" />
            ) : schedules.length === 0 ? (
              <p className="mt-3 rounded-lg border border-dashed p-4 text-center text-xs text-muted-foreground">
                No schedules yet. Create one above.
              </p>
            ) : (
              <ul className="mt-3 divide-y divide-border rounded-lg border border-border">
                {schedules.map(s => (
                  <li key={s.id} className="flex flex-wrap items-center gap-2 p-2.5 text-xs">
                    <Badge variant={s.enabled ? 'success' : 'muted'}>{s.enabled ? 'on' : 'off'}</Badge>
                    <span className="font-medium">{s.name || `${s.benchmark_name} · ${s.model_name}`}</span>
                    <span className="font-mono text-muted-foreground">{s.cron} ({s.tz})</span>
                    <span className="text-muted-foreground">{s.cron_description}</span>
                    <span className="ml-auto text-muted-foreground">
                      {s.next_run_at ? `next ${new Date(s.next_run_at).toLocaleString()}` : 'no next run'}
                    </span>
                    <Button size="xs" variant="outline" disabled={busy} onClick={() => void runNow(s.id)}>Run now</Button>
                    <Button size="xs" variant="outline" disabled={busy} onClick={() => void toggle(s.id, s.enabled)}>
                      {s.enabled ? 'Pause' : 'Enable'}
                    </Button>
                    <Button size="xs" variant="destructive" disabled={busy} onClick={() => void remove(s.id)}>Delete</Button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="mt-5 flex justify-end">
            <DialogPrimitive.Close asChild><Button variant="outline" size="sm">Close</Button></DialogPrimitive.Close>
          </div>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  )
}
