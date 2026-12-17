import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Progress } from '@/components/ui/progress'
import type { RunComposerController } from './useRunComposer'

/** Live run progress card (status, turn/docker notices, metric grid). */
export function LiveProgressCard({ composer }: { composer: RunComposerController }) {
  const { displayStatus, liveTurn, dockerWait, handleRefresh, runProgress } = composer
  if (!displayStatus) return null
  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-sm flex items-center gap-2">
          <span className={`w-2 h-2 rounded-full ${displayStatus.status?.includes('RUNNING') ? 'bg-emerald-500 animate-pulse' : 'bg-zinc-400'}`} />
          Live progress
          <span className="text-xs font-normal text-muted-foreground truncate hidden sm:inline">{displayStatus.status}</span>
          <Button variant="outline" size="xs" className="ml-auto" onClick={handleRefresh}>↻ Refresh</Button>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <Progress value={(displayStatus.progress || 0)*100} />
        {liveTurn && (
          <div className="flex items-center gap-3 px-3 py-2 rounded-lg bg-primary/10 border border-primary/20 text-xs">
            <span className="w-2 h-2 rounded-full bg-primary animate-pulse" />
            <span className="font-semibold">Turn {liveTurn.turn}/{liveTurn.max_turns}</span>
            <span className="text-muted-foreground">· {Math.round(liveTurn.elapsed)}s</span>
            <Progress value={(liveTurn.turn/liveTurn.max_turns)*100} className="flex-1 h-1.5 ml-2" />
          </div>
        )}
        {dockerWait && (
          <div className="flex items-center gap-3 px-3 py-2 rounded-lg bg-amber-500/10 border border-amber-500/30 text-xs">
            <span className="w-2 h-2 rounded-full bg-amber-500 animate-pulse" />
            <span className="font-semibold">Docker unavailable</span>
            <span className="text-muted-foreground">{dockerWait.message}</span>
          </div>
        )}
        <div className="grid grid-cols-2 gap-2">
          {[
            { label:'Throughput', value: displayStatus.avg_tps },
            { label:'TTFT', value: displayStatus.avg_ttft },
            { label:'Accuracy', value: displayStatus.accuracy },
            { label:'Tokens', value: displayStatus.token_stats || '—' },
            { label:'ETA', value: runProgress?.eta || '—' },
          ].map(m=>(
            <div key={m.label} className={`rounded-lg border bg-muted/40 px-3 py-2 ${m.label==='Tokens' ? 'col-span-2' : ''}`}>
              <div className="text-[10px] tracking-widest uppercase text-muted-foreground">{m.label}</div>
              <div className="font-mono text-[12px] mt-1 break-words">{String(m.value)}</div>
            </div>
          ))}
        </div>
      </CardContent>
    </Card>
  )
}
