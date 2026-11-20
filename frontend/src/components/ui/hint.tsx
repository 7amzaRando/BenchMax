import { useId, type ReactNode } from 'react'

/**
 * Inline help. The explanation renders only after a deliberate hover
 * (~600 ms, via CSS transition-delay — zero JS timers) or on keyboard
 * focus (immediately, no delay). Use it instead of always-visible hint
 * paragraphs to keep dense settings/forms quiet.
 */
export function Hint({ text }: { text: ReactNode }) {
  const id = useId()
  const stop = (e: React.SyntheticEvent) => { e.preventDefault(); e.stopPropagation() }
  return (
    <span className="group/hint relative ml-1.5 inline-flex align-middle">
      <span
        role="button"
        tabIndex={0}
        aria-label="More info"
        aria-describedby={id}
        onMouseDown={stop}
        onClick={stop}
        onKeyDown={(e) => { if (e.key === ' ' || e.key === 'Enter') e.preventDefault() }}
        className="inline-flex h-3.5 w-3.5 cursor-help items-center justify-center rounded-full border border-border text-muted-foreground transition-colors hover:border-foreground/40 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
      >
        <svg width="9" height="9" viewBox="0 0 10 10" fill="none" aria-hidden="true">
          <circle cx="5" cy="1.7" r="0.85" fill="currentColor" />
          <path d="M5 3.9v3.4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      </span>
      <span
        id={id}
        role="tooltip"
        className="pointer-events-none absolute left-1/2 top-full z-50 mt-1.5 w-64 max-w-[80vw] -translate-x-1/2 scale-95 rounded-md border border-border bg-[var(--card-bg)] px-2.5 py-1.5 text-left text-[11px] font-normal normal-case leading-snug tracking-normal text-foreground opacity-0 shadow-lg transition-all duration-150 delay-0 group-hover/hint:translate-y-0 group-hover/hint:scale-100 group-hover/hint:opacity-100 group-hover/hint:delay-[600ms] group-focus-within/hint:scale-100 group-focus-within/hint:opacity-100"
      >
        {text}
      </span>
    </span>
  )
}
