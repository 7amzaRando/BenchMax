import { useMemo, useState } from 'react'
import type { ExportFormatValue } from '@/components/ui/export-format-select'
import { HistoryStatsStrip } from '@/components/history/HistoryStatsStrip'
import { RunsList } from '@/components/history/RunsList'
import { HistoryToolbar } from '@/components/history/HistoryToolbar'
import { SplitHandle } from '@/components/history/SplitHandle'
import { HistoryDialogs } from '@/components/history/HistoryDialogs'
import { RunDetailsPane } from '@/components/history/RunDetailsPane'
import { useSplitPane } from '@/components/history/useSplitPane'
import { useRunDetails } from '@/components/history/useRunDetails'
import { useRunHistory } from '@/components/history/useRunHistory'
import { useBatchComparison } from '@/components/history/useBatchComparison'

type SelectedFormat = 'CSV' | 'JSON' | 'XLSX'

const RETRY_TERMINAL = ['COMPLETED', 'ERROR', 'FAILED', 'HALTED']
// Rescore only makes sense once a run has stopped changing. A run still
// RUNNING/PENDING/PAUSED would be re-graded against a moving result set.
const RESCORE_TERMINAL = ['COMPLETED', 'FAILED', 'HALTED']

export default function HistoryResultsTab({ onRerun }: { onRerun?: (model: string, benchmark: string, params: Record<string, unknown>) => void }) {
  const [loadError, setLoadError] = useState<string | null>(null)
  const [exportFormat, setExportFormat] = useState<ExportFormatValue>('CSV')
  const [selFormat, setSelFormat] = useState<SelectedFormat>('CSV')

  const batch = useBatchComparison(setLoadError)
  const details = useRunDetails(setLoadError)
  const history = useRunHistory({
    selectedRunId: details.selectedRunId,
    onOpenRun: details.loadDetails,
    onDetachRun: details.detach,
    onClearDetails: () => { details.detach(); details.clearDiff(); batch.reset() },
    setLoadError,
  })
  const split = useSplitPane()

  const selectedRun = useMemo(
    () => history.visibleRuns.find(r => r['Run ID'] === details.selectedRunId) || null,
    [history.visibleRuns, details.selectedRunId],
  )
  const canRetry = details.failedCount > 0 && !!selectedRun && RETRY_TERMINAL.includes(selectedRun.Status)
  const canRescore = !!selectedRun && RESCORE_TERMINAL.includes(selectedRun.Status)
  const retryBenchName = details.runDetails?.benchmark_name || selectedRun?.Benchmark || ''

  return (
    <div className="space-y-5 max-w-[1680px] w-full">
      {/* stats — compact strip (label + number on one line) so the runs list gets the height */}
      <HistoryStatsStrip stats={history.stats} />

      {loadError && <div className="rounded-lg border border-red-200 bg-red-50 text-red-700 dark:bg-red-950/30 dark:text-red-300 dark:border-red-900 px-3 py-2 text-xs">{loadError}</div>}

      {/* master–detail: the run list drives a persistent analysis pane on the right */}
      <div
        ref={split.splitRef}
        className="grid grid-cols-1 xl:grid-cols-[minmax(0,var(--split-left))_6px_minmax(0,1fr)] gap-0 xl:gap-5 items-start"
        style={{ '--split-left': `${split.splitPct}%` } as React.CSSProperties}
      >
        <div className="space-y-4 min-w-0">
          <HistoryToolbar
            history={history}
            exportFormat={exportFormat}
            onExportFormatChange={setExportFormat}
            selFormat={selFormat}
            onSelFormatChange={setSelFormat}
            onCompareSelected={() => batch.compareSelected(history.selectedIds)}
          />

          <RunsList
            runs={history.paginatedRuns}
            totalRuns={history.filteredRuns.length}
            selectedIds={history.selectedIds}
            selectedRunId={details.selectedRunId}
            sortColumn={history.sortColumn}
            sortDir={history.sortDir}
            onSort={history.handleSort}
            onRowClick={history.handleRowClick}
            onToggleOne={history.toggleOne}
            onToggleAll={history.toggleAllOnPage}
            onRerun={onRerun}
            onResume={history.handleResume}
            onDelete={history.setDeleteTarget}
            onLoadBatch={batch.loadBatch}
            notes={{
              editingId: history.editingNotes,
              value: history.notesValue,
              saving: history.notesSaving,
              onChange: history.setNotesValue,
              onSave: history.saveNotes,
              onEdit: history.beginEditNotes,
              onCancel: () => history.setEditingNotes(null),
            }}
            page={history.safePage}
            totalPages={history.totalPages}
            onPrevious={() => history.setPage(p => p - 1)}
            onNext={() => history.setPage(p => p + 1)}
            historyFilter={history.historyFilter}
          />
        </div>{/* ── end left column: master list ── */}

        <SplitHandle split={split} />

        <RunDetailsPane
          details={details}
          history={history}
          batch={batch}
          exportFormat={exportFormat}
          onExportFormatChange={setExportFormat}
          canRetry={canRetry}
          canRescore={canRescore}
          retryBenchName={retryBenchName}
          onRetry={failureType => { if (details.selectedRunId !== null) void details.handleRetryFailed(details.selectedRunId, details.failedCount, failureType, history.loadRuns) }}
        />
      </div>{/* ── end master–detail grid ── */}

      <HistoryDialogs history={history} details={details} />
    </div>
  )
}
