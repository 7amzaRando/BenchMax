import { Fragment } from 'react'
import * as api from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { accuracyTone, intMetric, pctTone, sampleTokens } from './format'

export interface SampleGroup {
  name: string
  rows: api.RunSample[]
  correct: number
  total: number
  pct: number
}

export type SampleSortCol = 'task' | 'result' | 'ttft' | 'tps' | 'tokens' | 'elapsed'
export interface SampleSort { col: SampleSortCol; dir: 'asc' | 'desc' }

export interface QuestionsTableProps {
  runDetails: api.RunDetails
  sampleGroups: SampleGroup[]
  visibleSampleGroups: SampleGroup[]
  sampleCategoryFilter: string
  onCategoryFilterChange: (value: string) => void
  sampleSort: SampleSort | null
  onSampleSort: (col: SampleSortCol) => void
  sampleColumnFlags: { elapsed: boolean; error: boolean }
  sampleColumnCount: number
  detailsLoading: boolean
  onLoadAllSamples: () => void
  onInspect: (sample: api.RunSample) => void
}

/** Questions header (category filter + load-all) and the per-sample table. */
export function QuestionsTable({
  runDetails, sampleGroups, visibleSampleGroups, sampleCategoryFilter, onCategoryFilterChange,
  sampleSort, onSampleSort, sampleColumnFlags, sampleColumnCount, detailsLoading,
  onLoadAllSamples, onInspect,
}: QuestionsTableProps) {
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs font-semibold">Questions</span>
        <Badge variant="outline" className="font-mono">{runDetails.samples?.length || 0}</Badge>
        {(runDetails.samples_total ?? 0) > (runDetails.samples?.length || 0) && (
          <Button
            variant="link"
            size="xs"
            loading={detailsLoading}
            loadingText="Loading samples…"
            onClick={onLoadAllSamples}
          >
            Showing {runDetails.samples?.length || 0} of {runDetails.samples_total} — Load all samples
          </Button>
        )}
        {sampleGroups.length > 1 && (
          <select className="h-7 text-xs rounded-lg border bg-card px-2 ml-auto" value={sampleCategoryFilter} onChange={e=>onCategoryFilterChange(e.target.value)}>
            <option value="__all">All categories ({sampleGroups.length})</option>
            {sampleGroups.map(g=><option key={g.name} value={g.name}>{g.name} — {g.correct}/{g.total} ({g.pct}%)</option>)}
          </select>
        )}
      </div>
      <div className="overflow-auto rounded-lg border max-h-80">
        <table className="w-full text-sm">
          <thead className="bg-muted/70 sticky top-0 text-xs">
            <tr>
              {([
                { col: 'task', label: 'Task', align: 'left' },
                { col: 'result', label: 'Result', align: 'left' },
                { col: 'ttft', label: 'TTFT', align: 'right' },
                { col: 'tps', label: 'TPS', align: 'right' },
                { col: 'tokens', label: 'Tokens', align: 'right', title: 'Total tokens generated for this sample (thinking + response)' },
                ...(sampleColumnFlags.elapsed ? [{ col: 'elapsed', label: 'Elapsed', align: 'right' }] : []),
              ] as { col: SampleSortCol; label: string; align: 'left' | 'right'; title?: string }[]).map(h => (
                <th key={h.col} scope="col" aria-sort={sampleSort?.col === h.col ? (sampleSort.dir === 'asc' ? 'ascending' : 'descending') : 'none'} className={`p-2 font-semibold ${h.align === 'right' ? 'text-right' : 'text-left'}`} title={h.title}>
                  <button
                    type="button"
                    onClick={() => onSampleSort(h.col)}
                    aria-pressed={sampleSort?.col === h.col}
                    title={`Sort by ${h.label}`}
                    className={`inline-flex items-center gap-1 hover:text-foreground ${sampleSort?.col === h.col ? 'text-foreground' : ''}`}
                  >
                    {h.label}{sampleSort?.col === h.col && <span className="text-primary">{sampleSort.dir === 'asc' ? '▲' : '▼'}</span>}
                  </button>
                </th>
              ))}
              {sampleColumnFlags.error && <th scope="col" className="p-2 text-left font-semibold">Error</th>}
            </tr>
          </thead>
          <tbody className="divide-y">
            {visibleSampleGroups.map(g=>(
              <Fragment key={`cat-${g.name}`}>
                <tr className="bg-muted/60">
                  <td colSpan={sampleColumnCount} className="px-2 py-1.5">
                    <div className="flex items-center gap-2">
                      <span className="text-[10px] font-semibold uppercase tracking-widest text-muted-foreground">{g.name}</span>
                      <span className="text-[11px] font-mono text-muted-foreground">{g.correct}/{g.total}</span>
                      <span className={`text-[11px] font-mono font-semibold ${accuracyTone(`${g.pct}%`)}`}>{g.pct}%</span>
                      <div className="ml-auto w-24 h-1 rounded-full bg-muted overflow-hidden"><div className={`h-full ${pctTone(g.pct)}`} style={{ width:`${g.pct}%` }} /></div>
                    </div>
                  </td>
                </tr>
                {g.rows.map((s,i)=>(
                  <tr key={`${g.name}-${i}`} className="hover:bg-muted/40">
                    <td className="p-2 font-mono text-xs">
                      <button
                        type="button"
                        aria-label={`Inspect sample ${api.sampleTask(s) || '—'}`}
                        title="Inspect stored sample metadata and scoring"
                        className="text-left hover:text-primary hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-[var(--ring)]"
                        onClick={() => onInspect(s)}
                      >
                        {api.sampleTask(s) || '—'}
                      </button>
                    </td>
                    <td className="p-2">{s.Correct==='✅' ? '✅':'❌'}</td>
                    <td className="p-2 font-mono text-xs text-right tabular-nums">{api.sampleTtft(s)}</td>
                    <td className="p-2 font-mono text-xs text-right tabular-nums">{api.sampleTps(s)}</td>
                    <td className="p-2 font-mono text-xs text-right tabular-nums">{intMetric(sampleTokens(s))}</td>
                    {sampleColumnFlags.elapsed && <td className="p-2 font-mono text-xs text-right tabular-nums">{api.sampleElapsed(s)}</td>}
                    {sampleColumnFlags.error && <td className="p-2 text-xs text-muted-foreground max-w-[220px] truncate" title={api.sampleError(s)}>{api.sampleError(s) || '—'}</td>}
                  </tr>
                ))}
              </Fragment>
            ))}
            {!visibleSampleGroups.length && <tr><td colSpan={sampleColumnCount} className="p-4 text-center text-xs text-muted-foreground">No questions in this category</td></tr>}
          </tbody>
        </table>
      </div>
    </>
  )
}
