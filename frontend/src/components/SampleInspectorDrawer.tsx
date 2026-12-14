import * as React from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import * as api from '@/lib/api'
import { LoadingState } from '@/components/ui/loading-state'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { CopyButton } from '@/components/ui/copy-button'

/** Sections recorded in `sample_meta_json` that are worth surfacing at a glance.
 *  The full recursive tree below still shows every other key. */
const HIGHLIGHT_KEYS = [
  'usage', 'itl', 'tokens_by_phase', 'http_requests', 'sse_lines', 'bytes_received',
  'raw_sse_sha256', 'tool_calls', 'answer_shape', 'request_messages', 'anti_loop',
  'scorer_rev', 'error_category', 'sample_config',
] as const

interface SampleInspectorDrawerProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  sample?: api.RunSample
  meta: api.SampleMetaResponse | null
  loading?: boolean
  error?: string
}

const isRecord = (v: unknown): v is Record<string, unknown> =>
  v !== null && typeof v === 'object' && !Array.isArray(v)

// Empty strings and missing values are first-class outcomes: show a marker,
// never a silent blank (audit protocol — "empty means something").
function Empty() {
  return <span className="italic text-amber-500">— not recorded</span>
}

function shown(value: unknown): React.ReactNode {
  if (value === undefined || value === null || value === '') return <Empty />
  return <>{String(value)}</>
}

function primitiveText(value: unknown): string {
  if (value === undefined) return 'undefined (missing)'
  if (value === null) return 'null'
  if (typeof value === 'string') return value === '' ? '"" (empty)' : JSON.stringify(value)
  if (typeof value === 'number' || typeof value === 'boolean' || typeof value === 'bigint') return String(value)
  try { return JSON.stringify(value) ?? String(value) } catch { return String(value) }
}

/** Recursive, collapsible JSON viewer. Top-level nodes start open; deeper ones
 *  start collapsed so large `request_messages` / `raw_sse` blobs stay navigable. */
function JsonNode({ label, value, depth = 0 }: { label?: string; value: unknown; depth?: number }) {
  const pad = { paddingLeft: depth * 12 }
  if (!isRecord(value) && !Array.isArray(value)) {
    return (
      <div className="flex flex-wrap gap-x-2 py-0.5 leading-relaxed" style={pad}>
        {label !== undefined && <span className="shrink-0 text-sky-300 dark:text-sky-400">{label}:</span>}
        <span className="min-w-0 break-all text-foreground/90">{primitiveText(value)}</span>
      </div>
    )
  }
  const entries: [string, unknown][] = Array.isArray(value)
    ? value.map((v, i) => [String(i), v])
    : Object.entries(value)
  const kind = Array.isArray(value) ? 'array' : 'object'
  return (
    <details open={depth < 1} className="py-0.5">
      <summary
        className="cursor-pointer list-none select-none rounded px-1 py-0.5 hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-[var(--ring)]"
        style={pad}
      >
        <span aria-hidden className="mr-1 text-muted-foreground">▾</span>
        {label !== undefined && <span className="text-sky-300 dark:text-sky-400">{label}: </span>}
        <span className="text-muted-foreground">{`${kind} (${entries.length})`}</span>
      </summary>
      <div className="ml-2 border-l border-border/60 pl-2">
        {entries.length === 0 ? (
          <div className="py-0.5 text-[11px] italic text-amber-500" style={pad}>empty {kind} — no data recorded</div>
        ) : entries.map(([key, child]) => (
          <JsonNode key={key} label={key} value={child} depth={depth + 1} />
        ))}
      </div>
    </details>
  )
}

function Field({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[minmax(96px,34%)_1fr] gap-2 py-1 text-xs">
      <span className="text-muted-foreground">{label}</span>
      <span className="min-w-0 break-words font-mono text-foreground/90">{value}</span>
    </div>
  )
}

function Section({ title, action, children }: { title: string; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="rounded-lg border bg-muted/20 p-3">
      <div className="mb-1.5 flex items-center justify-between gap-2">
        <h3 className="text-[11px] font-semibold uppercase tracking-widest text-muted-foreground">{title}</h3>
        {action}
      </div>
      {children}
    </section>
  )
}

export function SampleInspectorDrawer({
  open, onOpenChange, sample, meta, loading = false, error,
}: SampleInspectorDrawerProps) {
  const metaObj = meta?.sample_meta
  const scores = meta?.scoring_details
  const hasMeta = isRecord(metaObj) && Object.keys(metaObj).length > 0
  const malformedMeta = meta !== null && metaObj !== undefined && !isRecord(metaObj) && !Array.isArray(metaObj)
  const hasScores = (isRecord(scores) || Array.isArray(scores))
    && Object.keys(scores as Record<string, unknown>).length > 0
  const sections = isRecord(metaObj) ? HIGHLIGHT_KEYS.filter(k => k in metaObj) : []
  const usage = isRecord(metaObj) && isRecord(metaObj.usage) ? metaObj.usage : null

  const rawJson = React.useMemo(() => {
    try { return JSON.stringify(metaObj ?? {}, null, 2) } catch { return '{}' }
  }, [metaObj])

  const correct = meta?.correct ?? (sample?.Correct === '✅' || sample?.Correct === true)
  const taskId = meta?.task_id ?? api.sampleTask(sample ?? {})
  const finishReason = meta?.finish_reason ?? (sample?.['Finish Reason'] as string | undefined)
  const errorCategory = meta?.error_category ?? (sample?.['Error Category'] as string | undefined)
  const attemptIndex = meta?.attempt_index ?? (sample?.Attempt as number | undefined)
  const promptTokens = sample?.['Prompt Tokens'] ?? sample?.prompt_tokens ?? usage?.prompt_tokens

  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm" />
        <DialogPrimitive.Content className="fixed right-0 top-0 z-50 h-full w-[min(680px,100vw)] overflow-auto border-l bg-card p-6 shadow-2xl">
          <div className="mb-5 flex items-start justify-between gap-3">
            <div className="min-w-0">
              <DialogPrimitive.Title className="text-base font-bold">Sample inspector</DialogPrimitive.Title>
              <DialogPrimitive.Description className="mt-1 text-xs text-muted-foreground">
                Stored telemetry and scoring data for one sample — read-only, no model calls.
              </DialogPrimitive.Description>
            </div>
            <DialogPrimitive.Close asChild>
              <Button variant="ghost" size="sm" aria-label="Close sample inspector" className="shrink-0 px-2">✕</Button>
            </DialogPrimitive.Close>
          </div>

          {loading && (
            <div className="mb-3 rounded-lg border bg-muted/40 px-3 py-2">
              <LoadingState label="Loading sample metadata…" />
            </div>
          )}
          {error && (
            <div role="alert" className="mb-3 rounded-lg border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">
              {error}
            </div>
          )}

          <div className="space-y-3">
            <Section title="Identity">
              <Field label="Task ID" value={shown(taskId)} />
              <div className="grid grid-cols-[minmax(96px,34%)_1fr] gap-2 py-1 text-xs">
                <span className="text-muted-foreground">Result</span>
                <span>
                  <Badge variant={correct ? 'success' : 'danger'} className="font-mono">
                    {correct ? 'CORRECT' : 'FAILED'}
                  </Badge>
                </span>
              </div>
              <Field label="Error message" value={shown(meta?.error_message || sample?.Error || sample?.error_message)} />
              <Field label="Finish reason" value={shown(finishReason)} />
              <Field label="Error category" value={shown(errorCategory)} />
              <Field label="Attempt index" value={shown(attemptIndex)} />
            </Section>

            <Section title="Timing & tokens">
              <Field label="Elapsed" value={sample ? shown(api.sampleElapsed(sample)) : <Empty />} />
              <Field label="TPS" value={sample ? shown(api.sampleTps(sample)) : <Empty />} />
              <Field label="TTFT" value={sample ? shown(api.sampleTtft(sample)) : <Empty />} />
              <Field label="Thinking tokens" value={shown(sample?.Thinking)} />
              <Field label="Response tokens" value={shown(sample?.Response)} />
              <Field label="Prompt tokens" value={shown(promptTokens)} />
            </Section>

            <Section
              title="Sample meta"
              action={<CopyButton value={rawJson} className="shrink-0" />}
            >
              {sections.length > 0 && (
                <div className="mb-2 flex flex-wrap gap-1" aria-label="Sample meta sections present">
                  {sections.map(k => <Badge key={k} variant="outline" className="font-mono text-[10px]">{k}</Badge>)}
                </div>
              )}
              {malformedMeta && (
                <div role="alert" className="mb-2 rounded border border-amber-300 bg-amber-50 px-2 py-1.5 text-[11px] text-amber-800 dark:bg-amber-950/30 dark:text-amber-300">
                  Sample metadata is malformed — expected an object, got {typeof metaObj}.
                </div>
              )}
              {!hasMeta && !malformedMeta && (
                loading
                  ? <div className="rounded border border-dashed px-3 py-3"><LoadingState label="Loading sample metadata…" /></div>
                  : <div role="status" className="rounded border border-dashed px-3 py-3 text-xs text-muted-foreground">
                      {meta === null
                        ? 'No sample metadata loaded for this sample.'
                        : 'No sample metadata was recorded for this sample.'}
                    </div>
              )}
              {hasMeta && (
                <div className="max-h-[46vh] overflow-auto rounded border bg-background/40 p-2 font-mono text-[11px]">
                  <JsonNode label="sample_meta" value={metaObj} />
                </div>
              )}
            </Section>

            <Section title="Scoring details">
              {hasScores ? (
                <div className="max-h-[32vh] overflow-auto rounded border bg-background/40 p-2 font-mono text-[11px]">
                  <JsonNode label="scoring_details" value={scores} />
                </div>
              ) : (
                <div role="status" className="rounded border border-dashed px-3 py-2 text-xs text-muted-foreground">
                  No scoring details were recorded for this sample.
                </div>
              )}
            </Section>
          </div>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  )
}
