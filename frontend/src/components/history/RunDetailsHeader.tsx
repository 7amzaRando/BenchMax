import * as api from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { CardHeader, CardTitle } from '@/components/ui/card'
import { RetryFailedMenu } from './RetryFailedMenu'

export interface RunDetailsHeaderProps {
  runDetails: api.RunDetails
  selectedRunId: number | null
  canRetry: boolean
  canRescore: boolean
  retryBusy: boolean
  rescoreBusy: boolean
  retryRuntimeGenerated: boolean
  retryBenchName: string
  failedCount: number
  failureBreakdown?: api.RunDetails['failure_breakdown']
  failureTotal: number
  retryMenuOpen: boolean
  onRetryMenuOpenChange: (open: boolean) => void
  retryMaxTokens: string
  onRetryMaxTokensChange: (value: string) => void
  onRetry: (failureType?: api.FailureType) => void
  onRescoreClick: () => void
  onCopyCard: (runId: number) => void
}

/** Sticky run-details card header: identity badges, retry controls, rescore, trusted card. */
export function RunDetailsHeader({
  runDetails, selectedRunId, canRetry, canRescore, retryBusy, rescoreBusy,
  retryRuntimeGenerated, retryBenchName, failedCount, failureBreakdown, failureTotal,
  retryMenuOpen, onRetryMenuOpenChange, retryMaxTokens, onRetryMaxTokensChange,
  onRetry, onRescoreClick, onCopyCard,
}: RunDetailsHeaderProps) {
  return (
    <CardHeader className="xl:sticky xl:top-0 z-20 rounded-t-xl border-b bg-card/95 backdrop-blur">
      <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
        Run #{selectedRunId}
        {runDetails.benchmark_name==='NIAHS' && runDetails.context_length && <Badge variant="outline" className="font-mono text-xs" title={typeof runDetails.context_length==='number' ? `${runDetails.context_length.toLocaleString()} tokens` : String(runDetails.context_length)}>{typeof runDetails.context_length==='number' ? `${Math.floor((runDetails.context_length as number)/1024)}K` : String(runDetails.context_length)}</Badge>}
        {runDetails.benchmark_name && <Badge variant="soft">{runDetails.benchmark_name}</Badge>}
        <Badge variant="outline" className="font-mono text-xs" title="Whether repetition/loop detection was disabled for this run. Use detection-off runs as clean dataset input.">Detection {runDetails.detection_off ? 'OFF' : 'ON'}</Badge>
        {!!runDetails.termination_reason && <Badge variant="outline" className="text-xs" title={runDetails.error_class ? `Error class: ${runDetails.error_class}` : undefined}>End: {runDetails.termination_reason}{runDetails.failed_at_index ? ` @${runDetails.failed_at_index}` : ''}</Badge>}
        {!!runDetails.run_meta?.dataset_sha256 && <Badge variant="outline" className="font-mono text-xs" title={`Dataset: ${runDetails.run_meta?.dataset_file || 'unknown'} (${runDetails.run_meta?.dataset_samples ?? '?'} samples)`}>dataset {String(runDetails.run_meta.dataset_sha256).slice(0, 8)}</Badge>}
        {api.normalizeQuantization(runDetails.run_meta?.model_quantization) && <Badge variant="outline" className="font-mono text-xs" title="Quantization captured when the run started">quant {api.normalizeQuantization(runDetails.run_meta?.model_quantization)}</Badge>}
        {!!runDetails.retry_of && <Badge variant="outline" className="text-xs" title={`This run re-ran only the failed samples of run ${runDetails.retry_of}`}>↻ Retry of run {runDetails.retry_of}</Badge>}
        {(runDetails.retry_count ?? 0) > 0 && <Badge variant="soft" className="font-mono text-xs" title="Accuracy after re-scoring this run's failed samples (in place or via a retry chain) — latest result per question wins">↻ {runDetails.retry_count} {runDetails.retry_count===1?'retry':'retries'} · effective accuracy {runDetails.effective_correct}/{runDetails.effective_total} ({runDetails.effective_accuracy}%)</Badge>}
        {(runDetails.anti_loop?.rejected ?? 0) > 0 && <Badge variant="soft" className="font-mono text-xs" title="Anti-loop rejected samples. Tokens/time saved are upper bounds (assumes the model would have run to max_tokens).">↻ {runDetails.anti_loop?.rejected} · {((runDetails.anti_loop?.tokens_saved ?? 0) >= 1000 ? `${Math.round((runDetails.anti_loop?.tokens_saved ?? 0) / 1000)}K` : (runDetails.anti_loop?.tokens_saved ?? 0))} tok · {((runDetails.anti_loop?.time_saved_s ?? 0) >= 3600 ? `${((runDetails.anti_loop?.time_saved_s ?? 0) / 3600).toFixed(1)}h` : (runDetails.anti_loop?.time_saved_s ?? 0) >= 60 ? `${Math.round((runDetails.anti_loop?.time_saved_s ?? 0) / 60)}m` : `${runDetails.anti_loop?.time_saved_s ?? 0}s`)} saved</Badge>}
        {canRetry && (
          <RetryFailedMenu
            runtimeGenerated={retryRuntimeGenerated}
            benchmarkName={retryBenchName}
            busy={retryBusy}
            failedCount={failedCount}
            failureTotal={failureTotal}
            failureBreakdown={failureBreakdown}
            maxTokens={retryMaxTokens}
            onMaxTokensChange={onRetryMaxTokensChange}
            open={retryMenuOpen}
            onOpenChange={onRetryMenuOpenChange}
            onRetry={onRetry}
          />
        )}
        <Button
          variant="outline" size="xs" className="ml-auto"
          aria-label="Rescore run"
          disabled={!canRescore}
          loading={rescoreBusy}
          loadingText="Rescoring…"
          title={canRescore ? 'Re-grade stored responses with current scorers — no model calls' : 'Rescore is available only for completed, failed or halted runs'}
          onClick={onRescoreClick}
        >
          Rescore
        </Button>
        <Button variant="outline" size="xs" onClick={() => selectedRunId !== null && onCopyCard(selectedRunId)}>Copy trusted card</Button>
      </CardTitle>
    </CardHeader>
  )
}
