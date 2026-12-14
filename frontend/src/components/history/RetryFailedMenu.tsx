import { useEffect, useRef } from 'react'
import { Button } from '@/components/ui/button'
import type { FailureType } from '@/lib/api'
import { RETRY_FAILURE_LABELS } from './format'

export interface RetryFailedMenuProps {
  runtimeGenerated: boolean
  benchmarkName: string
  busy: boolean
  failedCount: number
  failureTotal: number
  failureBreakdown?: Partial<Record<FailureType, number>>
  maxTokens: string
  onMaxTokensChange: (value: string) => void
  open: boolean
  onOpenChange: (open: boolean) => void
  onRetry: (failureType?: FailureType) => void
}

/** Split retry button + hand-built failure-type menu (keyboard/outside-click behaviour included). */
export function RetryFailedMenu({
  runtimeGenerated, benchmarkName, busy, failedCount, failureTotal, failureBreakdown,
  maxTokens, onMaxTokensChange, open, onOpenChange, onRetry,
}: RetryFailedMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)

  // The failure-type picker is a hand-built menu (no radix dropdown dependency).
  // Give it the keyboard/outside-click behaviour a role="menu" promises.
  useEffect(() => {
    if (!open) return
    const menu = menuRef.current
    if (!menu) return
    const items = () => Array.from(menu.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')).filter(el => !el.disabled)
    ;(items()[0] ?? menu).focus()
    const onPointerDown = (e: Event) => {
      const target = e.target as Node
      if (menu.contains(target) || triggerRef.current?.contains(target)) return
      onOpenChange(false)
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      onOpenChange(false)
      triggerRef.current?.focus()
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open, onOpenChange])

  // Roving focus: arrows/Home/End move between enabled items of the open menu.
  function handleRetryMenuKeys(e: React.KeyboardEvent<HTMLDivElement>) {
    if ((e.target as HTMLElement).tagName === 'INPUT') return
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return
    const menu = menuRef.current
    if (!menu) return
    const items = Array.from(menu.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')).filter(el => !el.disabled)
    if (!items.length) return
    e.preventDefault()
    const current = items.indexOf(document.activeElement as HTMLButtonElement)
    const next = e.key === 'Home' ? 0
      : e.key === 'End' ? items.length - 1
      : e.key === 'ArrowDown' ? (current < 0 ? 0 : (current + 1) % items.length)
      : (current < 0 ? items.length - 1 : (current - 1 + items.length) % items.length)
    items[next].focus()
  }

  const runtimeReason = runtimeGenerated
    ? `${benchmarkName} generates its samples at runtime — failed samples cannot be retried; re-run instead`
    : undefined

  return (
    <span className="relative inline-flex items-stretch">
      <Button
        variant="outline" size="xs" className="rounded-r-none"
        disabled={runtimeGenerated}
        loading={busy}
        loadingText="Retrying…"
        title={runtimeReason ?? `Re-run the ${failedCount} failed samples in place`}
        onClick={() => onRetry()}
      >
        Retry failed ({failedCount})
      </Button>
      <Button
        ref={triggerRef}
        variant="outline" size="xs" className="rounded-l-none border-l-0 px-1.5"
        aria-label="Retry failed by failure type"
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={runtimeGenerated}
        title={runtimeReason ?? 'Retry only one failure class (repetition, skipped, …)'}
        onClick={() => onOpenChange(!open)}
        onKeyDown={e => { if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); onOpenChange(true) } }}
      >
        ▾
      </Button>
      {open && (
        <div
          ref={menuRef}
          role="menu"
          aria-label="Retry failure types"
          onKeyDown={handleRetryMenuKeys}
          className="absolute right-0 top-full z-30 mt-1 min-w-[13rem] rounded-lg border border-border bg-card p-1 text-xs shadow-lg"
        >
          <button
            type="button" role="menuitem"
            className="flex w-full items-center justify-between gap-3 rounded-md px-2 py-1.5 text-left hover:bg-muted/60 focus:bg-muted/60 focus:outline-none"
            onClick={() => { onRetry(); triggerRef.current?.focus() }}
          >
            <span>All failed</span>
            <span className="font-mono text-muted-foreground">{failureTotal}</span>
          </button>
          {RETRY_FAILURE_LABELS.map(({ key, label }) => {
            const count = failureBreakdown?.[key] ?? 0
            return (
              <button
                key={key} type="button" role="menuitem" disabled={count === 0}
                className="flex w-full items-center justify-between gap-3 rounded-md px-2 py-1.5 text-left hover:bg-muted/60 focus:bg-muted/60 focus:outline-none disabled:cursor-not-allowed disabled:opacity-40"
                onClick={() => { onRetry(key); triggerRef.current?.focus() }}
              >
                <span>{label}</span>
                <span className="font-mono text-muted-foreground">{count}</span>
              </button>
            )
          })}
          <div className="mt-1 border-t border-border pt-1">
            <label className="flex items-center justify-between gap-2 px-2 py-1.5 text-muted-foreground">
              <span title="Applies to the next retry from this menu — useful to give truncated no-answer samples more room">Max tokens</span>
              <input
                type="number" min={1} inputMode="numeric" placeholder="default"
                aria-label="Max completion tokens for this retry"
                value={maxTokens}
                onChange={e => onMaxTokensChange(e.target.value)}
                onKeyDown={e => e.stopPropagation()}
                className="w-24 rounded-md border border-border bg-background px-2 py-1 text-right font-mono text-xs text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
              />
            </label>
          </div>
        </div>
      )}
    </span>
  )
}
