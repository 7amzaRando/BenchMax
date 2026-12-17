import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Hint } from '@/components/ui/hint'
import { useToast } from '@/components/ui/toast-provider'
import ExportFormatSelect, { type ExportFormatValue } from '@/components/ui/export-format-select'
import * as api from '@/lib/api'
import { PAGE_SIZE } from './RunsList'
import { ResumeQueueBanner } from './ResumeQueueBanner'
import type { RunHistoryController } from './useRunHistory'

type SelectedFormat = 'CSV' | 'JSON' | 'XLSX'

interface HistoryToolbarProps {
  history: RunHistoryController
  exportFormat: ExportFormatValue
  onExportFormatChange: (format: ExportFormatValue) => void
  selFormat: SelectedFormat
  onSelFormatChange: (format: SelectedFormat) => void
  onCompareSelected: () => void
}

/** Left column header: list actions, filter, bulk-selection bar and queued runs. */
export function HistoryToolbar({ history, exportFormat, onExportFormatChange, selFormat, onSelFormatChange, onCompareSelected }: HistoryToolbarProps) {
  const { toast } = useToast()
  const { filteredRuns, visibleRuns, historyTotal, runs, selectedIds } = history
  return (
    <>
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="text-sm font-semibold tracking-tight">All runs</h2>
        <Badge variant="outline" className="font-mono">{filteredRuns.length}/{visibleRuns.length}</Badge>
        <div className="ml-auto flex gap-2 items-center">
          <ExportFormatSelect value={exportFormat} onChange={onExportFormatChange} />
          <Button variant="outline" size="sm" onClick={() =>
            api.downloadAuthorized(
              exportFormat === 'MD' ? '/export/history/markdown' : `/export/history?format=${exportFormat}`,
              exportFormat === 'MD' ? 'all_history.md' : `all_history.${exportFormat === 'XLSX' ? 'xlsx' : exportFormat.toLowerCase()}`,
            ).catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
          }>Export all</Button>
          <Button variant="outline" size="sm" onClick={() => history.loadRuns()}>Refresh</Button>
        </div>
      </div>

      <div className="flex gap-3 items-center">
        <div className="relative w-full max-w-sm">
          <Input placeholder="Filter by model, benchmark or status…" value={history.historyFilter} onChange={e => history.setHistoryFilter(e.target.value)} className="h-8 text-xs pr-8" />
          {history.historyFilter && (
            <button
              type="button" aria-label="Clear filter" title="Clear filter"
              onClick={() => history.setHistoryFilter('')}
              className="absolute right-1 top-1/2 -translate-y-1/2 rounded p-1 text-muted-foreground hover:text-foreground hover:bg-muted"
            >✕</button>
          )}
        </div>
        <span className="text-xs text-muted-foreground hidden sm:inline">{filteredRuns.length} shown · {PAGE_SIZE}/page<Hint text="Ctrl+click toggles a run, Shift+click selects a range." /></span>
        {historyTotal > runs.length && (
          <button type="button" onClick={() => history.loadRuns(0)} className="text-xs text-primary hover:underline">
            Load all {historyTotal} runs
          </button>
        )}
      </div>

      {selectedIds.size > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs">
          <Badge variant="outline" className="font-mono">{selectedIds.size} selected</Badge>
          <Button variant="outline" size="xs" onClick={onCompareSelected}>Compare selected</Button>
          <Button variant="outline" size="xs" onClick={history.copySelectedCards}>Copy {selectedIds.size > 1 ? `${selectedIds.size} cards` : 'card'}</Button>
          <ExportFormatSelect
            compact value={selFormat} onChange={onSelFormatChange}
            formats={[{ value: 'CSV', label: 'CSV' }, { value: 'JSON', label: 'JSON' }, { value: 'XLSX', label: 'Excel' }]}
            ariaLabel="Selected export format"
          />
          <Button variant="outline" size="xs" onClick={() =>
            api.downloadAuthorized(
              `/export/selected?run_ids=${[...selectedIds].sort((a, b) => a - b).join(',')}&format=${selFormat}`,
              `selected_runs.${selFormat === 'XLSX' ? 'xlsx' : selFormat.toLowerCase()}`,
            ).catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
          }>Export selected</Button>
          <Button variant="destructive" size="xs" onClick={() => history.setDeleteTargets([...selectedIds].sort((a, b) => a - b))}>Delete</Button>
          <Button variant="ghost" size="xs" onClick={history.clearSelection}>Clear</Button>
        </div>
      )}

      {history.resumeQueue.length > 0 && (
        <ResumeQueueBanner queue={history.resumeQueue} onMove={history.handleMoveQueued} onCancel={history.handleCancelQueued} />
      )}
    </>
  )
}
