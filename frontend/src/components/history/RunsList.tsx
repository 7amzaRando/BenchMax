import type { HistoryEntry } from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { CopyButton } from '@/components/ui/copy-button'
import { accuracyTone } from './format'

export const PAGE_SIZE = 25
const RESUMMABLE = ['PAUSED', 'HALTED', 'ERROR']

interface RunsListNotes {
  editingId: number | null
  value: string
  saving: boolean
  onChange: (value: string) => void
  onSave: (runId: number) => void
  onEdit: (runId: number) => void
  onCancel: () => void
}

interface RunsListProps {
  runs: HistoryEntry[]
  totalRuns: number
  selectedIds: Set<number>
  selectedRunId: number | null
  sortColumn: string
  sortDir: 'asc' | 'desc'
  onSort: (col: string) => void
  onRowClick: (e: React.MouseEvent | React.KeyboardEvent, runId: number, globalIndex: number) => void
  onToggleOne: (runId: number) => void
  onToggleAll: () => void
  onRerun?: (model: string, benchmark: string, params: Record<string, unknown>) => void
  onResume: (runId: number) => void
  onDelete: (runId: number) => void
  onLoadBatch: (batch: string) => void
  notes: RunsListNotes
  page: number
  totalPages: number
  onPrevious: () => void
  onNext: () => void
  historyFilter: string
}

function RunRow({ run: r, globalIndex, isSelected, selectedIds, onRowClick, onToggleOne, onRerun, onResume, onDelete, onLoadBatch, notes }: {
  run: HistoryEntry
  globalIndex: number
  isSelected: boolean
  selectedIds: Set<number>
  onRowClick: RunsListProps['onRowClick']
  onToggleOne: RunsListProps['onToggleOne']
  onRerun: RunsListProps['onRerun']
  onResume: RunsListProps['onResume']
  onDelete: RunsListProps['onDelete']
  onLoadBatch: RunsListProps['onLoadBatch']
  notes: RunsListNotes
}) {
  const statusDot = r.Status === 'COMPLETED' ? 'bg-emerald-500' : r.Status === 'ERROR' || r.Status === 'FAILED' ? 'bg-red-500' : r.Status === 'RUNNING' ? 'bg-amber-500 animate-pulse' : 'bg-zinc-400'
  const statusBadge: 'success' | 'danger' | 'warning' | 'secondary' = r.Status === 'COMPLETED' ? 'success' : r.Status === 'ERROR' || r.Status === 'FAILED' ? 'danger' : r.Status === 'RUNNING' ? 'warning' : 'secondary'
  return (
    <div
      data-run-id={r['Run ID']}
      role="listitem"
      tabIndex={0}
      aria-selected={isSelected}
      aria-label={`Run ${r['Run ID']}, ${r.Model}, ${r.Benchmark}, ${r.Status}, ${r.Accuracy} — Enter to open`}
      className={`group cursor-pointer outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--ring)] ${isSelected ? 'bg-primary/10' : 'hover:bg-muted/40'}`}
      onClick={e => onRowClick(e, r['Run ID'], globalIndex)}
      onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onRowClick(e, r['Run ID'], globalIndex) } }}
    >
      <div className="flex items-center gap-3 px-3 py-2.5">
        <span onClick={e => e.stopPropagation()} onKeyDown={e => e.stopPropagation()} className="shrink-0">
          <input type="checkbox" aria-label={`Select run ${r['Run ID']}`} checked={selectedIds.has(r['Run ID'])} onChange={() => onToggleOne(r['Run ID'])} />
        </span>
        <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${statusDot}`} aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 min-w-0">
            <span className="font-mono text-[11px] font-medium shrink-0 whitespace-nowrap">#{r['Run ID']}{(r['Retry Count'] ?? 0) > 0 ? <span className="text-muted-foreground" title={`Retried ${r['Retry Count']}x in place`}> ↻{r['Retry Count']}</span> : (r['Retry Of'] ? <span className="text-muted-foreground" title={`Retry of run ${r['Retry Of']}`}> ↻</span> : null)}</span>
            {(r['Anti-loop Rejected'] ?? 0) > 0 && <span className="text-muted-foreground shrink-0" title="Anti-loop rejected samples. Tokens/time saved are upper bounds (assumes the model would have run to max_tokens).">↻ {r['Anti-loop Rejected']} loop{(r['Anti-loop Rejected'] ?? 0) === 1 ? '' : 's'} · {(r['Anti-loop Tokens Saved'] ?? 0) >= 1000 ? `${Math.round((r['Anti-loop Tokens Saved'] ?? 0) / 1000)}K` : (r['Anti-loop Tokens Saved'] ?? 0)} tok · {(r['Anti-loop Time Saved S'] ?? 0) >= 3600 ? `${((r['Anti-loop Time Saved S'] ?? 0) / 3600).toFixed(1)}h` : (r['Anti-loop Time Saved S'] ?? 0) >= 60 ? `${Math.round((r['Anti-loop Time Saved S'] ?? 0) / 60)}m` : `${r['Anti-loop Time Saved S'] ?? 0}s`} saved</span>}
            {r['Scoring Stale'] ? <span className="text-amber-500 shrink-0" title={`Scored with revision ${r['Scoring Rev']} — current scoring semantics differ, compare with care`}>⚠</span> : null}
            <span className="truncate text-xs font-semibold" title={r.Model}>{r.Model}</span>
            <CopyButton value={r.Model} className="shrink-0 opacity-70 hover:opacity-100" />
            <span className="ml-auto shrink-0"><Badge variant={statusBadge} className="text-[10px]">{r.Status}</Badge></span>
          </div>
          <div className="flex items-center gap-2 mt-0.5 min-w-0 text-[11px] text-muted-foreground">
            <span className="truncate font-medium text-foreground/80" title={r.Benchmark}>{r.Benchmark}</span>
            {r.Benchmark === 'NIAHS' && r.Needles && r.Needles !== '—' ? <span className="shrink-0 font-mono">{r.Needles}</span> : <span className="shrink-0 whitespace-nowrap">{r['Avg Tokens'] ?? '—'} tok · med {r['Median Tokens'] ?? '—'}</span>}
            {r.Batch && r.Batch !== '—' && <button className="shrink-0 hover:text-primary underline decoration-dotted underline-offset-2" title={`Load batch summary (${r.Batch})`} onClick={e => { e.stopPropagation(); onLoadBatch(String(r.Batch)) }}>batch</button>}
          </div>
          {r.Notes && r.Notes !== '—' ? (
            <div className="text-[10px] text-muted-foreground truncate mt-0.5" title={r.Notes}>📝 {r.Notes}</div>
          ) : null}
        </div>
        <div className="shrink-0 w-14 text-right">
          <div className={`text-xs font-bold leading-none tabular-nums ${accuracyTone(r.Accuracy)}`}>{r.Accuracy}</div>
        </div>
        <div className="shrink-0 flex items-center gap-0.5" onClick={e => e.stopPropagation()} onKeyDown={e => e.stopPropagation()}>
          <Button variant="outline" size="xs" aria-label={`Re-run ${r.Benchmark}`} title={`Re-run ${r.Benchmark}`} className="px-2" onClick={() => onRerun?.(r.Model, r.Benchmark, {})}>↻</Button>
          {RESUMMABLE.includes(r.Status) && <Button variant="soft" size="xs" aria-label={`Resume run ${r['Run ID']}`} title={`Resume run ${r['Run ID']}`} className="px-2" onClick={() => onResume(r['Run ID'])}>▶</Button>}
          <Button variant="ghost" size="xs" aria-label={`Delete run #${r['Run ID']}`} title="Delete run" className="px-1.5 text-muted-foreground hover:text-red-600" onClick={() => onDelete(r['Run ID'])}>✕</Button>
        </div>
      </div>
      {notes.editingId === r['Run ID'] ? (
        <div className="flex gap-1 px-3 pb-2" onClick={e => e.stopPropagation()} onKeyDown={e => e.stopPropagation()}>
          <input className="flex-1 h-6 text-xs rounded border bg-card px-1.5" maxLength={2000} value={notes.value} onChange={e => notes.onChange(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') notes.onSave(r['Run ID']); if (e.key === 'Escape') notes.onCancel() }} autoFocus placeholder="Notes…" />
          <Button variant="ghost" size="xs" onClick={() => notes.onSave(r['Run ID'])} loading={notes.saving} loadingText="">✓</Button>
        </div>
      ) : (
        <div
          className={`px-3 pb-1.5 -mt-0.5 transition-opacity ${r.Notes && r.Notes !== '—' ? '' : 'opacity-0 group-hover:opacity-100 focus-within:opacity-100 [@media(hover:none)]:opacity-100'}`}
          onClick={e => e.stopPropagation()} onKeyDown={e => e.stopPropagation()}
        >
          <button className="text-[10px] text-muted-foreground hover:text-primary block text-left" onClick={() => notes.onEdit(r['Run ID'])}>＋ notes</button>
        </div>
      )}
    </div>
  )
}

/** Master list: select-all + sort header, two-line run rows, pagination. */
export function RunsList({
  runs, totalRuns, selectedIds, selectedRunId, sortColumn, sortDir, onSort, onRowClick,
  onToggleOne, onToggleAll, onRerun, onResume, onDelete, onLoadBatch, notes,
  page, totalPages, onPrevious, onNext, historyFilter,
}: RunsListProps) {
  return (
    <>
      <Card className="overflow-hidden">
        {/* master list header: select-all + sort (no table chrome — two-line rows, never scroll sideways) */}
        <div className="sticky top-0 z-10 backdrop-blur bg-muted/70 border-b flex items-center gap-1.5 px-3 py-2 text-[10px] tracking-widest uppercase text-muted-foreground">
          <input
            type="checkbox"
            className="mr-1.5"
            aria-label="Select all runs on this page"
            checked={runs.length > 0 && runs.every(r => selectedIds.has(r['Run ID']))}
            onChange={e => {
              e.stopPropagation()
              onToggleAll()
            }}
          />
          <span className="ml-1.5 normal-case tracking-normal text-muted-foreground/60">Sort</span>
          {[
            { k: 'Run ID', label: 'Run' },
            { k: 'Model', label: 'Model' },
            { k: 'Benchmark', label: 'Benchmark' },
            { k: 'Status', label: 'Status' },
            { k: 'Accuracy', label: 'Accuracy' },
          ].map(col => (
            <button
              key={col.k} type="button" onClick={() => onSort(col.k)}
              aria-pressed={sortColumn === col.k}
              title={`Sort by ${col.label}`}
              className={`px-1.5 py-1 rounded transition-colors whitespace-nowrap ${sortColumn === col.k ? 'text-foreground bg-muted' : 'hover:text-foreground hover:bg-muted'}`}
            >
              {col.label}{sortColumn === col.k && <span className="ml-1 text-primary">{sortDir === 'asc' ? '▲' : '▼'}</span>}
            </button>
          ))}
        </div>
        <CardContent className="p-0 overflow-y-auto max-h-[560px]">
          <div className="divide-y divide-border/60">
            {runs.map((r, i) => (
              <RunRow
                key={r['Run ID']}
                run={r}
                globalIndex={page * PAGE_SIZE + i}
                isSelected={selectedRunId === r['Run ID'] || selectedIds.has(r['Run ID'])}
                selectedIds={selectedIds}
                onRowClick={onRowClick}
                onToggleOne={onToggleOne}
                onRerun={onRerun}
                onResume={onResume}
                onDelete={onDelete}
                onLoadBatch={onLoadBatch}
                notes={notes}
              />
            ))}
            {!runs.length && <div className="px-4 py-12 text-center text-sm text-muted-foreground">{historyFilter ? 'No runs match filter' : 'No runs yet — start one from the Run tab.'}</div>}
          </div>
        </CardContent>
      </Card>

      {totalRuns > PAGE_SIZE && (
        <div className="flex items-center justify-center gap-3 text-sm">
          <Button variant="outline" size="sm" disabled={page===0} onClick={onPrevious}>Previous</Button>
          <span className="text-xs text-muted-foreground font-mono">Page {page+1} / {totalPages}</span>
          <Button variant="outline" size="sm" disabled={page>=totalPages-1} onClick={onNext}>Next</Button>
        </div>
      )}
    </>
  )
}
