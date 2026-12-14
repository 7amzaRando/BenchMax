import * as DialogPrimitive from '@radix-ui/react-dialog'
import type { RescorePreview } from '@/lib/api'
import { Button } from '@/components/ui/button'

export interface RescoreDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  preview: RescorePreview | null
  dryRun: boolean
  onDryRunChange: (value: boolean) => void
  onConfirm: () => void
  busy: boolean
}

/** Confirmation dialog with an inline dry-run choice for re-scoring stored responses. */
export function RescoreDialog({ open, onOpenChange, preview, dryRun, onDryRunChange, onConfirm, busy }: RescoreDialogProps) {
  return (
    <DialogPrimitive.Root open={open} onOpenChange={o => { if (!o) onOpenChange(false) }}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm" />
        <DialogPrimitive.Content className="fixed inset-0 z-50 flex items-center justify-center">
          <div className="w-full max-w-md mx-4 rounded-xl border border-primary/20 bg-card/95 p-6 shadow-2xl backdrop-blur-md animate-fadeInUp">
            <DialogPrimitive.Title className="text-lg font-bold text-foreground">Rescore stored responses</DialogPrimitive.Title>
            <DialogPrimitive.Description className="mt-2 text-sm text-muted-foreground">
              Re-grade stored responses with current scorers, no model calls.{' '}
              {preview?.result_count ?? 0} stored responses · mode {preview?.mode ?? '—'}.{' '}
              {dryRun
                ? 'Dry run: nothing will be saved — review the counts before running for real.'
                : 'This updates correctness and scoring details in place.'}
            </DialogPrimitive.Description>
            <label className="mt-4 flex items-center gap-2 text-xs text-foreground">
              <input
                type="checkbox"
                aria-label="Dry run first"
                checked={dryRun}
                onChange={e => onDryRunChange(e.target.checked)}
              />
              Dry run first
            </label>
            <div className="mt-6 flex justify-end gap-3">
              <DialogPrimitive.Close asChild><Button variant="outline" size="sm">Cancel</Button></DialogPrimitive.Close>
              <Button variant="destructive" size="sm" onClick={onConfirm} loading={busy} loadingText={dryRun ? 'Running dry run…' : 'Rescoring…'}>
                {dryRun ? 'Dry run' : 'Rescore'}
              </Button>
            </div>
          </div>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  )
}
