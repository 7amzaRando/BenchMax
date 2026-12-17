import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { SampleInspectorDrawer } from '@/components/SampleInspectorDrawer'
import { RescoreDialog } from './RescoreDialog'
import { PendingDeleteBar } from './PendingDeleteBar'
import type { RunHistoryController } from './useRunHistory'
import type { RunDetailsController } from './useRunDetails'

/** Modal layer of the History tab: delete confirms, rescore, sample inspector, delete-undo bar. */
export function HistoryDialogs({ history, details }: { history: RunHistoryController; details: RunDetailsController }) {
  return (
    <>
      <ConfirmDialog
        open={history.deleteTarget !== null}
        onOpenChange={o => { if (!o) history.setDeleteTarget(null) }}
        onConfirm={() => { if (history.deleteTarget !== null) history.handleDeleteRun(history.deleteTarget) }}
        title="Delete run"
        description={`Delete run #${history.deleteTarget}? It will be removed after an 8-second grace period — you can undo from the banner.`}
        confirmText="Delete"
      />
      <ConfirmDialog
        open={history.deleteTargets !== null}
        onOpenChange={o => { if (!o) history.setDeleteTargets(null) }}
        onConfirm={() => { if (history.deleteTargets !== null) history.handleDeleteRuns(history.deleteTargets) }}
        title={`Delete ${history.deleteTargets?.length || 0} runs`}
        description={`Delete runs ${history.deleteTargets?.join(', ')}? They will be removed after an 8-second grace period — you can undo from the banner.`}
        confirmText="Delete"
      />

      <RescoreDialog
        open={details.rescoreOpen}
        onOpenChange={details.setRescoreOpen}
        preview={details.rescorePreview}
        dryRun={details.rescoreDryRun}
        onDryRunChange={details.setRescoreDryRun}
        onConfirm={details.confirmRescore}
        busy={details.rescoreBusy}
      />

      <SampleInspectorDrawer
        open={details.inspected !== null}
        onOpenChange={o => { if (!o) details.closeInspector() }}
        sample={details.inspected?.sample}
        meta={details.inspected?.meta ?? null}
        loading={details.inspectLoading}
        error={details.inspectError || undefined}
      />

      {history.pendingDelete && (
        <PendingDeleteBar
          kind={history.pendingDelete.kind}
          count={history.pendingDelete.ids.length}
          seconds={history.pendingSeconds}
          onUndo={history.undoPendingDelete}
          onDeleteNow={history.flushPendingDeleteNow}
        />
      )}
    </>
  )
}
