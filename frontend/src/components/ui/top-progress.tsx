import { cn } from '@/lib/utils'

/**
 * Indeterminate top-of-content progress bar shown while a lazy tab chunk is
 * loading. Pure decoration: the surrounding fallback carries `aria-busy`.
 */
export function TopProgress({ className }: { className?: string }) {
  return (
    <div aria-hidden="true" className={cn('h-0.5 w-full overflow-hidden rounded-full bg-muted', className)}>
      <div className="h-full w-1/3 rounded-full bg-primary animate-progressIndeterminate" />
    </div>
  )
}
