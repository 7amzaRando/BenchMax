import { useCallback, useState } from 'react'
import { AlertDialog } from '@/components/ui/alert-dialog'
import { useAppDispatch, useAppSelector } from '@/lib/context'

const STORAGE_KEY = 'bm_docker_notice_dismissed'
const MAX_DISMISSED = 50

/** Persisted per-run dismissal: the same Docker notice never nags twice. */
function loadDismissed(): number[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    const parsed = raw ? JSON.parse(raw) : []
    return Array.isArray(parsed)
      ? parsed.filter((v): v is number => typeof v === 'number')
      : []
  } catch {
    return []
  }
}

/**
 * One popup when a run was stopped because Docker was unavailable or crashed.
 * Fed by `docker_notice` in the poll payload (backend marks the run with
 * `termination_reason = "docker_unavailable"`).
 */
export function DockerNoticeDialog() {
  const notice = useAppSelector(s => s.runStatus?.docker_notice)
  const dispatch = useAppDispatch()
  const [dismissed, setDismissed] = useState<number[]>(loadDismissed)

  const dismiss = useCallback((runId: number) => {
    setDismissed(prev => {
      if (prev.includes(runId)) return prev
      const next = [...prev, runId].slice(-MAX_DISMISSED)
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
      } catch {
        // Private mode / quota: dismissal just won't persist across reloads.
      }
      return next
    })
  }, [])

  const open = !!notice && !dismissed.includes(notice.run_id)

  const goToHistory = () => {
    if (notice) dismiss(notice.run_id)
    dispatch({ type: 'SET_ACTIVE_TAB', payload: 'history' })
  }

  return (
    <AlertDialog
      open={open}
      onOpenChange={next => {
        if (!next && notice) dismiss(notice.run_id)
      }}
      title="Docker unavailable"
      description={notice ? (
        <span className="space-y-2 block">
          <span className="block">{notice.message}</span>
          <span className="block text-xs opacity-80">
            Benchmark: {notice.benchmark} · Model: {notice.model}
          </span>
          <span className="block text-xs opacity-80">
            Non-Docker benchmarks keep running; this one was skipped.
          </span>
        </span>
      ) : ''}
      actions={[{ label: 'Open History', variant: 'outline', onClick: goToHistory }]}
    />
  )
}

export default DockerNoticeDialog
