// Mirrors the global CSS `prefers-reduced-motion` rule for recharts, whose
// SMIL/JS-driven animations CSS cannot reach. Import as
//   import { REDUCED_MOTION } from '@/lib/motion'
// and pass `isAnimationActive={!REDUCED_MOTION}` to chart series.
export const REDUCED_MOTION =
  typeof window !== 'undefined' &&
  typeof window.matchMedia === 'function' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches
