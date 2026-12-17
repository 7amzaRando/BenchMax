import { Button } from '@/components/ui/button'
import type { RunComposerController } from './useRunComposer'
import type { ModelQueueController } from './useModelQueue'

/** Start/schedule buttons plus run and queue control buttons. */
export function RunActions({ composer, queue, runMsg }: { composer: RunComposerController; queue: ModelQueueController; runMsg: string }) {
  const {
    connection, selectedModels, selectedBenchmarks, starting, handleStart, execKind,
    activeRunId, handlePause, handleResume, setHaltConfirmOpen, controlBusy, setScheduleOpen,
  } = composer
  const { queueState, handleQueuePause, handleQueueResume, setQueueSkipConfirmOpen, setQueueHaltConfirmOpen } = queue
  return (
    <div className="flex flex-wrap items-center gap-3 pt-1">
      <Button size="lg" onClick={handleStart} loading={starting} loadingText="Starting…" disabled={!connection.connected || !selectedModels.length || !selectedBenchmarks.length} className="min-w-[210px]">
        {execKind === 'queue' ? `Start queue (${selectedModels.length}×${selectedBenchmarks.length})` : execKind === 'batch' ? `Start batch (${selectedBenchmarks.length})` : 'Start benchmark'}
      </Button>
      <Button variant="outline" size="sm" onClick={() => setScheduleOpen(true)}
        disabled={!selectedModels.length || !selectedBenchmarks.length}
        title="Run this plan on a cron schedule">
        Schedule…
      </Button>
      {!connection.connected && <span className="text-xs text-amber-700 dark:text-amber-400">Connect a model first (⌘1) to enable Start.</span>}
      {connection.connected && (!selectedModels.length || !selectedBenchmarks.length) && <span className="text-xs text-muted-foreground">Select models + benchmarks</span>}
      {activeRunId && (
        <div className="flex gap-1.5">
          <Button variant="outline" size="sm" onClick={handlePause} loading={controlBusy === 'pause'} title="Pause this run" aria-label="Pause run">⏸</Button>
          <Button variant="outline" size="sm" onClick={handleResume} loading={controlBusy === 'resume'} title="Resume this run" aria-label="Resume run">▶</Button>
          <Button variant="destructive" size="sm" onClick={()=>setHaltConfirmOpen(true)} loading={controlBusy === 'halt'} aria-label="Halt run">⏹ Halt run</Button>
        </div>
      )}
      {queueState && !['completed','failed','idle','halted'].includes(queueState.status as string) && (
        <div className="flex gap-1.5">
          {!!queueState.run_id && (
            <>
              <Button variant="outline" size="sm" loading={controlBusy === 'queue-pause'} title="Pause current run (queue waits here)" aria-label="Pause current run" onClick={()=>handleQueuePause(queueState.run_id as number)}>⏸</Button>
              <Button variant="outline" size="sm" loading={controlBusy === 'queue-resume'} title="Resume current run in this queue" aria-label="Resume current run" onClick={()=>handleQueueResume(queueState.run_id as number)}>▶</Button>
            </>
          )}
          <Button variant="outline" size="sm" onClick={()=>setQueueSkipConfirmOpen(true)} loading={controlBusy === 'queue-skip'}>⏭ Skip</Button>
          <Button variant="destructive" size="sm" onClick={()=>setQueueHaltConfirmOpen(true)} loading={controlBusy === 'queue-halt'}>⏹ Halt queue</Button>
        </div>
      )}
      <span className="ml-auto text-xs text-muted-foreground max-w-[260px] truncate hidden sm:inline">{runMsg}</span>
    </div>
  )
}
