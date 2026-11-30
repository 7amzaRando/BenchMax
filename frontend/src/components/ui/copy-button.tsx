import * as React from "react"
import { Button } from "@/components/ui/button"
import { useToast } from "@/components/ui/toast-provider"

type ToastFn = ReturnType<typeof useToast>['toast']

// CopyButton also appears in tabs/tests that don't wrap a ToastProvider.
// The hook is called on every render (stable hook order); when no provider is
// present the always-rendered aria-live error is the visible fallback.
function useOptionalToast(): ToastFn | null {
  try {
    return useToast().toast
  } catch {
    return null
  }
}

interface CopyButtonProps {
  value: string
  className?: string
}

export function CopyButton({ value, className }: CopyButtonProps) {
  const [copied, setCopied] = React.useState(false)
  const [copyError, setCopyError] = React.useState<string | null>(null)
  const timeoutRef = React.useRef<ReturnType<typeof setTimeout> | null>(null)
  const errorId = React.useId()
  const toast = useOptionalToast()

  React.useEffect(() => {
    return () => {
      if (timeoutRef.current) clearTimeout(timeoutRef.current)
    }
  }, [])

  const handleCopy = React.useCallback(async (e: React.MouseEvent) => {
    e.stopPropagation()
    setCopyError(null)
    try {
      // LAN-over-HTTP browsers expose no clipboard API at all — calling
      // `navigator.clipboard.writeText` would throw before the await, so
      // check explicitly and surface a message the user can act on.
      if (!navigator.clipboard?.writeText) {
        throw new Error("Clipboard unavailable on this page (plain HTTP). Open the app over localhost/HTTPS or copy the text manually.")
      }
      await navigator.clipboard.writeText(value)
      setCopied(true)
      if (timeoutRef.current) clearTimeout(timeoutRef.current)
      timeoutRef.current = setTimeout(() => setCopied(false), 1500)
    } catch (err) {
      setCopied(false)
      const detail = err instanceof Error ? err.message : String(err)
      setCopyError(`Copy failed — ${detail}`)
      toast?.({ title: 'Copy failed', description: detail, variant: 'error' })
      console.warn("Failed to copy text", err)
    }
  }, [value, toast])

  return (
    <span className="inline-flex items-center gap-1">
      <Button
        variant="ghost"
        size="sm"
        className={`h-5 w-5 p-0 text-muted-foreground hover:text-foreground ${className}`}
        onClick={handleCopy}
        title="Copy to clipboard"
        aria-label="Copy to clipboard"
        aria-describedby={copyError ? errorId : undefined}
      >
        {copied ? (
          <span className="text-[10px] text-green-400 font-bold">✓</span>
        ) : (
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="10"
            height="10"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
            <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
          </svg>
        )}
      </Button>
      {copyError && (
        <span id={errorId} role="alert" aria-live="assertive" className="max-w-[240px] text-[10px] leading-tight text-red-500">
          {copyError}
        </span>
      )}
    </span>
  )
}
