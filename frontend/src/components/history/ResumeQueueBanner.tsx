import type { ResumeQueueEntry } from '@/lib/api'
import { Card, CardContent } from '@/components/ui/card'

/** Amber strip listing runs queued behind the active one; ↑↓ reorder, ✕ cancels. */
export function ResumeQueueBanner({ queue, onMove, onCancel }: {
  queue: ResumeQueueEntry[]
  onMove: (runId: number, direction: 'up' | 'down') => void
  onCancel: (runId: number) => void
}) {
  return (
    <Card className="border-amber-400/50 dark:border-amber-700 bg-amber-50/50 dark:bg-amber-950/20">
      <CardContent className="p-3 flex flex-wrap items-center gap-2 text-xs">
        <span aria-hidden className="text-sm">⏳</span>
        <span className="font-semibold text-amber-800 dark:text-amber-400">Queued to run</span>
        <span className="text-muted-foreground">starts one at a time, automatically, when the active run finishes — ↑↓ to reorder:</span>
        {queue.map((q, i) => (
          <span key={q.run_id} className="inline-flex items-center gap-1.5 rounded-full border border-amber-300 dark:border-amber-800 bg-card pl-2 pr-1 py-0.5 text-[11px] font-semibold">
            <span className="font-mono text-muted-foreground">#{q.position}</span>
            <span>#{q.run_id} {q.benchmark_name}</span>
            <span className="text-muted-foreground font-mono max-w-[150px] truncate" title={q.model_name}>{q.model_name}</span>
            <button type="button" aria-label={`Move run ${q.run_id} up`} title="Start sooner" disabled={i === 0} onClick={() => onMove(q.run_id, 'up')} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↑</button>
            <button type="button" aria-label={`Move run ${q.run_id} down`} title="Start later" disabled={i === queue.length - 1} onClick={() => onMove(q.run_id, 'down')} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↓</button>
            <button type="button" aria-label={`Cancel queued run ${q.run_id}`} title="Cancel — never auto-start" onClick={() => onCancel(q.run_id)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-red-600 hover:bg-muted">✕</button>
          </span>
        ))}
      </CardContent>
    </Card>
  )
}
