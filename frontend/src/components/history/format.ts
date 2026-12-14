import type { FailureType } from '@/lib/api'

export const fmtMetric = (v: unknown, digits = 1) =>
  v === undefined || v === null || Number.isNaN(Number(v)) ? '—' : Number(v).toFixed(digits)
export const intMetric = (v: unknown) =>
  v === undefined || v === null ? '—' : Number(v).toLocaleString()
// Accuracy is the one number people scan the run list for — color it by band so
// a 91% run and a 4% run never look the same at a glance.
export const accuracyTone = (acc?: string | null): string => {
  const n = parseFloat(String(acc ?? '').replace(/[^0-9.-]/g, ''))
  if (Number.isNaN(n)) return 'text-muted-foreground'
  return n >= 80 ? 'text-emerald-600 dark:text-emerald-400'
    : n >= 50 ? 'text-amber-600 dark:text-amber-400'
    : 'text-red-600 dark:text-red-400'
}
export const pctTone = (pct: number): string => pct >= 80 ? 'bg-emerald-500' : pct >= 50 ? 'bg-amber-500' : 'bg-red-500'
// Tokens for one sample: the stored API count when present, else the phase split.
export const sampleTokens = (s: { Tokens?: number; Thinking?: number; Response?: number }): number =>
  s.Tokens ?? ((s.Thinking || 0) + (s.Response || 0))

// Run summaries arrive as "Title\nKey: value | Key: value\n..." text. Split
// them into a title + key/value pairs so the pane can render a scannable grid
// instead of one wall of pre-wrapped text.
export function parseSummary(summary: string): { title?: string; pairs: [string, string][] } {
  const pairs: [string, string][] = []
  let title: string | undefined
  for (const line of summary.trim().split('\n').filter(Boolean)) {
    for (const chunk of line.split(' | ')) {
      const idx = chunk.indexOf(': ')
      if (idx > 0) pairs.push([chunk.slice(0, idx), chunk.slice(idx + 2)])
      else if (!title) title = chunk
      else pairs.push(['', chunk])
    }
  }
  return { title, pairs }
}
// fetchJson throws Error("HTTP <status>: <detail>"); keep that text in toasts.
export const errMsg = (e: unknown, fallback = 'Unexpected error') =>
  e instanceof Error ? (e.message || fallback) : (typeof e === 'string' && e ? e : fallback)

// Order/labels for the retry-by-failure-type menu. Keys must match
// backend.ops.failures.FAILURE_TYPES; zero-count buckets render disabled.
export const RETRY_FAILURE_LABELS: { key: FailureType; label: string }[] = [
  { key: 'repetition', label: 'Repetition detected' },
  { key: 'skipped', label: 'Docker skipped' },
  { key: 'wrong_answer', label: 'Wrong answer' },
  { key: 'no_answer', label: 'No answer' },
  { key: 'extraction', label: 'Extraction failed' },
  { key: 'execution', label: 'Execution failed' },
  { key: 'other', label: 'Other' },
]
