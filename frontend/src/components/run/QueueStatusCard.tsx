import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Progress } from '@/components/ui/progress'
import type { ModelQueueController } from './useModelQueue'

/** Live model-queue card (load → run → unload across models). */
export function QueueStatusCard({ queue }: { queue: ModelQueueController }) {
  const { queueState } = queue
  if (!queueState || !['running','pending','loading','paused','halted','completed','failed'].includes(queueState.status as string)) return null
  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-sm flex items-center gap-2">
          <span className={`w-2 h-2 rounded-full ${queueState.status==='running' ? 'bg-emerald-500 animate-pulse' : queueState.status==='completed' ? 'bg-emerald-600' : 'bg-red-500'}`} />
          Model queue — {(queueState.queue_id as string)?.slice(0,8) || '…'}
          <Badge variant={queueState.status==='running' ? 'warning' : queueState.status==='completed' ? 'success' : 'danger'} className="ml-1 capitalize">{queueState.status as string}</Badge>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <Progress value={(queueState.total_models as number)>0 ? (((queueState.current_model_index as number)+(queueState.status==='running'?1:0))/(queueState.total_models as number))*100 : 0} />
        <div className="grid grid-cols-2 gap-2">
          <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Models</div><div className="font-mono text-[12px] mt-1">{queueState.status==='running' ? (queueState.current_model_index as number)+1 : (queueState.current_model_index as number)}/{queueState.total_models as number}</div></div>
          <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Current model</div><div className="font-mono text-xs mt-1 truncate">{(queueState.models as string[])?.[queueState.current_model_index as number] || '—'}</div></div>
          <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Current benchmark</div><div className="font-mono text-xs mt-1 truncate">{(queueState.current_benchmark as string) || '—'}</div></div>
          <div className="rounded-lg border bg-muted/40 px-3 py-2"><div className="text-[10px] tracking-widest uppercase text-muted-foreground">Status</div><div className="font-mono text-xs mt-1 truncate">{(queueState.message as string) || '—'}</div></div>
        </div>
        {queueState.accuracy!==undefined && (
          <>
            {(queueState.total_samples as number)>0 && <Progress value={((queueState.sample_progress as number||0)/(queueState.total_samples as number))*100} className="h-1" />}
            <div className="grid grid-cols-2 gap-2">
              {[
                { label:'Throughput', value: queueState.avg_tps },
                { label:'TTFT', value: queueState.avg_ttft },
                { label:'Accuracy', value: queueState.accuracy },
                { label:'Tokens', value: (queueState.token_stats as string) || '—' },
              ].map(m=>(
                <div key={m.label} className={`rounded-lg border bg-muted/40 px-3 py-2 ${m.label==='Tokens' ? 'col-span-2' : ''}`}><div className="text-[10px] tracking-widest uppercase text-muted-foreground">{m.label}</div><div className="font-mono text-[12px] mt-1 break-words">{String(m.value)}</div></div>
              ))}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  )
}
