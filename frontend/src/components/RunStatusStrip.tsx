import { memo, useState } from 'react'
import { useAppSelector } from '@/lib/context'
import { errorMessage } from '@/lib/utils'
import * as api from '@/lib/api'
import { Button } from '@/components/ui/button'
import { useToast } from '@/components/ui/toast-provider'

/**
 * Global run strip, shown on every tab while a run is active.
 *
 * Pause/resume live here so a run can be controlled from anywhere — the Run
 * tab's own controls are only reachable when that tab is open. Resume sends an
 * empty body on purpose: the backend reuses the run's stored settings.
 */
export default memo(function RunStatusStrip({ runId }: { runId: number }) {
  const rp = useAppSelector(s => s.runStatus?.run_progress)
  const { toast } = useToast()
  const [busy, setBusy] = useState(false)

  if (!rp) return null

  const status = rp.status || ''
  const paused = status === 'PAUSED'
  const running = status === 'RUNNING'
  const canToggle = running || paused
  const label = rp.active_task || `Run #${runId}`
  const counts = typeof rp.current === 'number' && rp.total ? ` (${rp.current}/${rp.total})` : ''

  async function toggle() {
    setBusy(true)
    try {
      const r = paused ? await api.resumeRun(runId, {}) : await api.pauseRun(runId)
      toast({
        title: paused ? 'Run resumed' : 'Run paused',
        description: r.status,
        variant: 'success',
      })
    } catch (e) {
      toast({
        title: paused ? 'Resume failed' : 'Pause failed',
        description: errorMessage(e),
        variant: 'error',
      })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mb-5 rounded-xl border bg-card shadow-sm px-4 py-3 flex items-center gap-3 text-xs">
      <span
        className={`w-2 h-2 rounded-full shrink-0 ${paused ? 'bg-sky-500' : 'bg-amber-500 animate-pulse'}`}
        aria-hidden="true"
      />
      <span className="font-mono font-medium truncate">{label}</span>
      <span className="text-muted-foreground truncate">{status}{counts}</span>
      {running && rp.eta && (
        <span className="text-muted-foreground hidden lg:inline">ETA {rp.eta}</span>
      )}
      <div className="ml-auto flex items-center gap-3 shrink-0">
        <span className="font-mono text-muted-foreground hidden md:inline">
          {rp.accuracy} · {rp.avg_tps} · {rp.token_stats}
        </span>
        {canToggle && (
          <Button
            size="xs"
            variant="outline"
            onClick={toggle}
            loading={busy}
            title={paused ? 'Resume this run' : 'Pause this run — resume from the same sample'}
            aria-label={paused ? 'Resume run' : 'Pause run'}
          >
            {paused ? '▶ Resume' : '⏸ Pause'}
          </Button>
        )}
      </div>
    </div>
  )
})
