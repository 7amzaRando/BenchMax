import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import type { BatchProgressController } from './useBatchProgress'

/** Running-batch card: overall progress, ETA and per-benchmark rows. */
export function BatchProgressCard({ batch }: { batch: BatchProgressController }) {
  const { activeBatchData, batchSummary, batchEta } = batch
  if (!activeBatchData) return null
  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-sm flex items-center gap-2">
          <span className="w-2 h-2 rounded-full bg-violet-500 animate-pulse" />
          Batch — {(activeBatchData.batch_id as string)?.slice(0,8)}
          <span className="text-xs font-normal text-muted-foreground">{activeBatchData.completed as number}/{activeBatchData.total as number} completed</span>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <Progress value={(activeBatchData.progress as number)*100} />
        <div className="grid grid-cols-3 gap-2">
          <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Current</div><div className="font-mono text-xs mt-1 truncate">{(activeBatchData.current_benchmark as string) || '—'}</div></div>
          <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Completed</div><div className="font-mono text-[12px] mt-1">{activeBatchData.completed as number}/{activeBatchData.total as number}</div></div>
          <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">ETA</div><div className="font-mono text-[12px] mt-1">{(activeBatchData.eta as string) || '—'}</div>{batchEta && <div className="text-[10px] text-muted-foreground mt-0.5 leading-tight" title="Estimated from your recent run history for these benchmarks; updates as runs finish">{batchEta.text}</div>}</div>
        </div>
        {batchSummary && batchSummary.length > 0 && (
          <div className="rounded-lg border divide-y overflow-hidden">
            {batchSummary.map(row => {
              const bench = String(row.Benchmark)
              const runId = Number(row['Run ID']) || 0
              const status = String(row.Status || '').toUpperCase()
              const isCurrent = bench === activeBatchData.current_benchmark
              const isDoneRow = status === 'COMPLETED'
              const isRunningRow = status === 'RUNNING'
              const isFailedRow = status === 'FAILED' || status === 'HALTED'
              const total = Number(row.Total ?? 0)
              const acc = total > 0 && row.Accuracy != null ? String(row.Accuracy) : '—'
              const tpsNum = typeof row['Avg TPS'] === 'number' ? row['Avg TPS'] : parseFloat(String(row['Avg TPS'] ?? ''))
              const tpsText = Number.isFinite(tpsNum) && tpsNum > 0 ? `${Math.round(tpsNum)} t/s` : null
              const statusText = isDoneRow ? 'done' : isRunningRow ? 'running…' : isFailedRow ? (status === 'FAILED' ? 'failed' : 'halted') : 'waiting'
              const statusTone = isDoneRow ? 'text-emerald-600 dark:text-emerald-400' : isRunningRow ? 'text-amber-600 dark:text-amber-400' : isFailedRow ? 'text-red-500' : 'text-muted-foreground'
              return (
                <div key={`${runId}-${bench}`} className={`flex items-center gap-2.5 pl-2.5 pr-3 py-2 text-xs border-l-2 ${isCurrent ? 'bg-primary/5 border-l-primary' : 'border-l-transparent'}`}>
                  {isDoneRow
                    ? <svg className="w-3.5 h-3.5 text-emerald-500 shrink-0" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M3 8.5l3.5 3.5L13 4.5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/></svg>
                    : isRunningRow
                      ? <span className="w-2 h-2 rounded-full bg-amber-400 animate-pulse shrink-0" aria-hidden="true" />
                      : isFailedRow
                        ? <span className="w-2 h-2 rounded-full bg-red-500 shrink-0" aria-hidden="true" />
                        : <span className="w-2 h-2 rounded-full bg-zinc-400 shrink-0" aria-hidden="true" />}
                  <span className="font-semibold truncate">{bench}</span>
                  <span className="font-mono text-[10px] text-muted-foreground shrink-0">#{runId}</span>
                  <div className="ml-auto flex items-center gap-3 shrink-0">
                    {tpsText && <span className="font-mono text-[10px] text-muted-foreground">{tpsText}</span>}
                    <span className="font-mono text-[11px] w-14 text-right">{acc}</span>
                    <span className={`text-[10px] w-14 text-right ${statusTone}`}>{statusText}</span>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </CardContent>
    </Card>
  )
}
