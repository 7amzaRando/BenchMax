import type { SplitPaneController } from './useSplitPane'

/** Drag handle that resizes the run list vs. the analysis pane (xl only). */
export function SplitHandle({ split }: { split: SplitPaneController }) {
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize run list and analysis pane"
      aria-valuenow={split.splitPct}
      aria-valuemin={25}
      aria-valuemax={75}
      tabIndex={0}
      title="Drag to resize · double-click to reset"
      onPointerDown={split.onSplitPointerDown}
      onPointerMove={split.onSplitPointerMove}
      onPointerUp={split.endSplitDrag}
      onPointerCancel={split.endSplitDrag}
      onDoubleClick={() => split.commitSplit(45)}
      onKeyDown={e => {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return
        e.preventDefault()
        split.commitSplit(Math.min(75, Math.max(25, split.splitPct + (e.key === 'ArrowLeft' ? -2 : 2))))
      }}
      className="hidden xl:flex self-stretch min-h-[60vh] cursor-col-resize touch-none items-center justify-center rounded-full hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
    >
      <div aria-hidden className="h-16 w-1 rounded-full bg-border" />
    </div>
  )
}
