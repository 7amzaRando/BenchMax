import { memo } from 'react'

/**
 * Empty state for chart containers — an honest "nothing to show yet" instead
 * of a blank canvas. Dashed inner panel: the canonical "insert content here"
 * affordance (Notion/Linear) rather than a dead space.
 */
export default memo(function ChartEmpty({ message, className = '' }: { message: string; className?: string }) {
  return (
    <div role="status" className={`flex flex-col items-center justify-center gap-2 px-6 text-center h-full rounded-lg border border-dashed border-border bg-muted/20 ${className}`}>
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="text-muted-foreground/60">
        <path d="M3 3v18h18" />
        <path d="M7 15l4-6 4 4 6-9" strokeDasharray="3 3" />
      </svg>
      <p className="text-xs text-muted-foreground">{message}</p>
    </div>
  )
})
