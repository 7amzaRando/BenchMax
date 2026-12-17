import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { SkeletonCard } from '@/components/Skeleton'
import { RunTelemetryCharts } from '@/components/RunTelemetryCharts'
import ChartEmpty from '@/components/ui/chart-empty'
import type { ExportFormatValue } from '@/components/ui/export-format-select'
import type * as api from '@/lib/api'
import { RunDetailsHeader } from './RunDetailsHeader'
import { RunSummaryCard } from './RunSummaryCard'
import { QuestionsTable } from './QuestionsTable'
import { DiffPanel } from './DiffPanel'
import { ConversationPanel } from './ConversationPanel'
import { RunChartsGrid } from './RunChartsGrid'
import { BatchSummaryPanel } from './BatchSummaryPanel'
import { ComparisonPanel } from './ComparisonPanel'
import { DangerZone } from './DangerZone'
import type { RunDetailsController } from './useRunDetails'
import type { RunHistoryController } from './useRunHistory'
import type { BatchComparisonController } from './useBatchComparison'

interface RunDetailsPaneProps {
  details: RunDetailsController
  history: RunHistoryController
  batch: BatchComparisonController
  exportFormat: ExportFormatValue
  onExportFormatChange: (format: ExportFormatValue) => void
  canRetry: boolean
  canRescore: boolean
  retryBenchName: string
  onRetry: (failureType?: api.FailureType) => void
}

/** Right column: everything about the selected run plus batch/comparison panels. */
export function RunDetailsPane({ details, history, batch, exportFormat, onExportFormatChange, canRetry, canRescore, retryBenchName, onRetry }: RunDetailsPaneProps) {
  return (
    <aside className="space-y-4 min-w-0 xl:sticky xl:top-[4.5rem] xl:max-h-[calc(100vh-6rem)] xl:overflow-y-auto xl:pr-1" aria-label="Run details">
      {!details.runDetails && (
        details.detailsLoading ? (
          <div className="space-y-4" aria-busy="true" aria-label="Loading run details">
            <SkeletonCard />
            <SkeletonCard />
          </div>
        ) : (
          <Card>
            <CardHeader><CardTitle className="text-sm">Run analysis</CardTitle></CardHeader>
            <CardContent className="h-48"><ChartEmpty message="Select a run from the list to see its full analysis." className="h-full" /></CardContent>
          </Card>
        )
      )}

      {details.runDetails && (
        <div className="space-y-4">
          <Card>
            <RunDetailsHeader
              runDetails={details.runDetails}
              selectedRunId={details.selectedRunId}
              canRetry={canRetry}
              canRescore={canRescore}
              retryBusy={details.retryBusy}
              rescoreBusy={details.rescoreBusy}
              retryRuntimeGenerated={details.isRuntimeGenerated(retryBenchName)}
              retryBenchName={retryBenchName}
              failedCount={details.failedCount}
              failureBreakdown={details.failureBreakdown}
              failureTotal={details.failureTotal}
              retryMenuOpen={details.retryMenuOpen}
              onRetryMenuOpenChange={details.setRetryMenuOpen}
              retryMaxTokens={details.retryMaxTokens}
              onRetryMaxTokensChange={details.setRetryMaxTokens}
              onRetry={onRetry}
              onRescoreClick={details.handleRescoreClick}
              onCopyCard={history.copyCard}
            />
            <CardContent className="space-y-4">
              <RunSummaryCard
                summaryPairs={details.summaryPairs}
                exportFormat={exportFormat}
                onExportFormatChange={onExportFormatChange}
                exportBusy={details.exportBusy}
                onExport={() => details.handleExportRun(exportFormat)}
              />

              <QuestionsTable
                runDetails={details.runDetails}
                sampleGroups={details.sampleGroups}
                visibleSampleGroups={details.visibleSampleGroups}
                sampleCategoryFilter={details.sampleCategoryFilter}
                onCategoryFilterChange={details.setSampleCategoryFilter}
                sampleSort={details.sampleSort}
                onSampleSort={details.handleSampleSort}
                sampleColumnFlags={details.sampleColumnFlags}
                sampleColumnCount={details.sampleColumnCount}
                detailsLoading={details.detailsLoading}
                onLoadAllSamples={() => { if (details.selectedRunId !== null) void details.loadDetails(details.selectedRunId, true) }}
                onInspect={details.handleInspect}
              />

              <DiffPanel
                samples={details.runDetails.samples}
                selectedTask={details.selectedTask}
                onTaskChange={details.setSelectedTask}
                onGenerate={details.handleDiff}
                diffBusy={details.diffBusy}
                diffHtml={details.diffHtml}
                diffAttempted={details.diffAttempted}
                onClose={details.clearDiff}
              />

              <ConversationPanel
                conversation={details.conversation}
                selectedTask={details.selectedTask}
                showConversation={details.showConversation}
                onToggle={() => details.setShowConversation(v => !v)}
              />

              {details.selectedRunId !== null && <RunTelemetryCharts runId={details.selectedRunId} />}

              <RunChartsGrid
                runDetails={details.runDetails}
                tokenStats={details.tokenStats}
                ttftAvg={details.ttftAvg}
                tpsAvg={details.tpsAvg}
                depthData={details.depthData}
              />
            </CardContent>
          </Card>
        </div>
      )}

      <BatchSummaryPanel
        batchId={batch.batchId}
        onBatchIdChange={batch.setBatchId}
        onLoad={() => batch.loadBatch()}
        summary={batch.batchSummary}
      />

      <ComparisonPanel
        compareIds={batch.compareIds}
        onCompareIdsChange={batch.setCompareIds}
        onCompare={batch.handleCompare}
        comparison={batch.comparison}
        comparisonData={batch.comparisonData}
        exportFormat={exportFormat}
        onExport={() => batch.handleExportComparison(exportFormat)}
      />

      <DangerZone
        clearConfirm={history.clearConfirm}
        onClearConfirmChange={history.setClearConfirm}
        onClear={history.handleClear}
      />
    </aside>
  )
}
