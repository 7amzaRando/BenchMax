import { cn } from '@/lib/utils'
import { Spinner, type SpinnerProps } from './spinner'

export interface LoadingStateProps {
  label?: string
  size?: SpinnerProps['size']
  className?: string
}

/** Inline loading indicator with a live-region label for text placeholders. */
export function LoadingState({ label = 'Loading…', size = 'sm', className }: LoadingStateProps) {
  return (
    <div role="status" aria-live="polite" className={cn('flex items-center gap-2 text-xs text-muted-foreground', className)}>
      <Spinner size={size} />
      <span>{label}</span>
    </div>
  )
}

/** Centered loading state for blank full-screen gates and empty panels. */
export function LoadingScreen({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="min-h-screen bg-background text-foreground flex items-center justify-center">
      <LoadingState label={label} size="md" className="text-sm" />
    </div>
  )
}
