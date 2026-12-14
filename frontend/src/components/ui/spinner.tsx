import type { SVGAttributes } from 'react'
import { cn } from '@/lib/utils'

const SIZES = {
  xs: 'h-3 w-3',
  sm: 'h-3.5 w-3.5',
  md: 'h-4 w-4',
  lg: 'h-5 w-5',
} as const

export interface SpinnerProps extends SVGAttributes<SVGSVGElement> {
  size?: keyof typeof SIZES
}

/**
 * Decorative loading spinner. The surrounding control owns the accessible
 * name (`aria-busy` on a button, `role="status"` on a loading region), so the
 * SVG itself is hidden from assistive tech to avoid double announcements.
 * Motion is disabled globally under `prefers-reduced-motion` (index.css).
 */
export function Spinner({ size = 'sm', className, ...props }: SpinnerProps) {
  return (
    <svg
      aria-hidden="true"
      focusable="false"
      viewBox="0 0 24 24"
      fill="none"
      className={cn('animate-spin shrink-0', SIZES[size], className)}
      {...props}
    >
      <circle cx="12" cy="12" r="9" stroke="currentColor" strokeOpacity="0.25" strokeWidth="3" />
      <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  )
}
