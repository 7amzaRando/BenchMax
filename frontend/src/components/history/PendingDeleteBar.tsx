import { Button } from '@/components/ui/button'

export interface PendingDeleteBarProps {
  kind: 'single' | 'bulk' | 'clear'
  count: number
  seconds: number
  onUndo: () => void
  onDeleteNow: () => void
}

/** Fixed amber banner for the delete grace period (8s) with Undo / Delete now. */
export function PendingDeleteBar({ kind, count, seconds, onUndo, onDeleteNow }: PendingDeleteBarProps) {
  return (
    <div role="alert" aria-live="assertive" className="fixed bottom-4 left-4 z-50 w-[320px] rounded-xl border border-amber-400/60 dark:border-amber-700 bg-card shadow-xl text-xs p-3 flex flex-col gap-2">
      <div className="flex items-start gap-2">
        <span aria-hidden className="mt-0.5 text-sm leading-none text-amber-500">⚠</span>
        <div className="min-w-0">
          <div className="font-semibold text-amber-700 dark:text-amber-400">
            {kind === 'clear'
              ? 'All history pending deletion'
              : `${count} ${count === 1 ? 'run' : 'runs'} pending deletion`}
          </div>
          <div className="mt-0.5 text-muted-foreground">Server deletion in {seconds}s — undo to keep {kind === 'clear' ? 'everything' : 'them'}.</div>
        </div>
      </div>
      <div className="flex items-center justify-end gap-2">
        <Button variant="outline" size="xs" onClick={onUndo}>Undo</Button>
        <Button variant="destructive" size="xs" onClick={onDeleteNow}>Delete now ({seconds}s)</Button>
      </div>
    </div>
  )
}
