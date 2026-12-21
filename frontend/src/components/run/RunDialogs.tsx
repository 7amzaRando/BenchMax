import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { AlertDialog } from '@/components/ui/alert-dialog'
import ScheduleDialog from '@/components/ScheduleDialog'
import type { RunComposerController } from './useRunComposer'
import type { ModelQueueController } from './useModelQueue'

/** Modal layer of the Run tab: halt confirms, start errors and the schedule dialog. */
export function RunDialogs({ composer, queue }: { composer: RunComposerController; queue: ModelQueueController }) {
  const {
    haltConfirmOpen, setHaltConfirmOpen, handleHalt,
    queueHaltConfirmOpen, setQueueHaltConfirmOpen, handleHaltModelQueue,
    queueSkipConfirmOpen, setQueueSkipConfirmOpen, handleSkipModelQueue,
    errorDialog, setErrorDialog, scheduleOpen, setScheduleOpen,
    selectedModels, selectedBenchmarks, connection, useCustomTemp, temperature, maxTokens,
    systemPrompt, quickTest, disableRepDetection, contextLength, streamTimeout, streamRetries,
    runNotes, pauseOnNoAnswer,
  } = { ...composer, ...queue }
  return (
    <>
      <ConfirmDialog open={haltConfirmOpen} onOpenChange={setHaltConfirmOpen} onConfirm={()=>{ handleHalt(); setHaltConfirmOpen(false)}} title="Halt run?" description="Partial results are preserved. The run can be resumed later from where it stopped." />
      <ConfirmDialog open={queueHaltConfirmOpen} onOpenChange={setQueueHaltConfirmOpen} onConfirm={()=>{ handleHaltModelQueue(); setQueueHaltConfirmOpen(false)}} title="Halt model queue?" description="Current model will be unloaded and queue stopped." />
      <ConfirmDialog open={queueSkipConfirmOpen} onOpenChange={setQueueSkipConfirmOpen} onConfirm={()=>{ handleSkipModelQueue(); setQueueSkipConfirmOpen(false)}} title="Skip model?" confirmText="Skip" description="Skip current model and move to next." />
      <AlertDialog open={errorDialog.open} onOpenChange={o=>setErrorDialog(d=>({...d, open:o}))} title={errorDialog.title} description={errorDialog.description} actions={errorDialog.actions} />
      <ScheduleDialog
        open={scheduleOpen}
        onOpenChange={setScheduleOpen}
        models={selectedModels}
        benchmarks={selectedBenchmarks}
        params={{
          api_url: connection.apiUrl,
          temperature: useCustomTemp ? temperature : undefined,
          max_completion_tokens: maxTokens,
          system_prompt: systemPrompt,
          notes: runNotes.trim() || undefined,
          pause_on_no_answer: pauseOnNoAnswer,
          quick_test: quickTest,
          disable_repetition_detection: disableRepDetection,
          context_length: contextLength,
          stream_timeout: streamTimeout,
          stream_retries: streamRetries,
        }}
      />
    </>
  )
}
