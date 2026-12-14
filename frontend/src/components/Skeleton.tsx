import { memo } from 'react'

const SkeletonLine = memo(function SkeletonLine({ className = '' }: { className?: string }) {
  return <div className={`animate-pulse rounded bg-muted h-4 ${className}`} />
})

export const SkeletonCard = memo(function SkeletonCard() {
  return (
    <div className="rounded-xl border border-border bg-card p-4 space-y-3">
      <SkeletonLine className="w-1/3 h-5" />
      <SkeletonLine className="w-full" />
      <SkeletonLine className="w-2/3" />
    </div>
  )
})

export const SkeletonTable = memo(function SkeletonTable({ rows = 5 }: { rows?: number }) {
  return (
    <div className="rounded-xl border border-border bg-card overflow-hidden">
      <div className="bg-muted p-2">
        <SkeletonLine className="w-full h-3" />
      </div>
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="p-2 border-t border-border">
          <SkeletonLine className="w-full h-3" />
        </div>
      ))}
    </div>
  )
})

/** A row of metric tiles (Hardware / Leaderboard headers). */
export const SkeletonStatRow = memo(function SkeletonStatRow({ tiles = 4 }: { tiles?: number }) {
  return (
    <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
      {Array.from({ length: tiles }).map((_, i) => (
        <div key={i} className="rounded-xl border border-border bg-card p-4 space-y-2">
          <SkeletonLine className="w-1/2 h-3" />
          <SkeletonLine className="w-2/3 h-6" />
        </div>
      ))}
    </div>
  )
})

/** A chart card placeholder with a plot-shaped block. */
export const SkeletonChart = memo(function SkeletonChart() {
  return (
    <div className="rounded-xl border border-border bg-card p-4 space-y-3">
      <SkeletonLine className="w-1/4 h-4" />
      <div className="h-[120px] rounded-lg bg-muted/70 animate-pulse" />
    </div>
  )
})

/** Label + input pairs for form-heavy tabs (Run, Settings). */
export const SkeletonForm = memo(function SkeletonForm({ fields = 4 }: { fields?: number }) {
  return (
    <div className="rounded-xl border border-border bg-card p-4 space-y-4">
      {Array.from({ length: fields }).map((_, i) => (
        <div key={i} className="space-y-2">
          <SkeletonLine className="w-24 h-3" />
          <div className="h-9 w-full rounded-lg bg-muted animate-pulse" />
        </div>
      ))}
    </div>
  )
})
