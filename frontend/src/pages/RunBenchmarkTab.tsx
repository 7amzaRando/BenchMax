import { useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { RunPlanCard } from '@/components/run/RunPlanCard'
import { MissionControl } from '@/components/run/MissionControl'
import { useRunComposer, type ControlBusy } from '@/components/run/useRunComposer'
import { useModelQueue } from '@/components/run/useModelQueue'
import { useBatchProgress } from '@/components/run/useBatchProgress'

export default function RunBenchmarkTab() {
  const [runMsg, setRunMsg] = useState('')
  const [controlBusy, setControlBusy] = useState<ControlBusy>(null)
  const queue = useModelQueue({ setRunMsg, controlBusy, setControlBusy })
  const composer = useRunComposer({ setRunMsg, controlBusy, setControlBusy, onQueueStarted: queue.markQueueStarted })
  const batch = useBatchProgress()
  const { connection, needsDocker, dockerReady, needsDockerPartial, needsVision, modelQuant, contextWindow, planLabel } = composer

  return (
    <div className="max-w-[1680px] w-full">
      {/* header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-full text-xs font-semibold border ${connection.connected ? 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/30 dark:text-emerald-300 dark:border-emerald-900' : 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/30 dark:text-amber-300 dark:border-amber-900'}`}>
            <span className={`w-1.5 h-1.5 rounded-full ${connection.connected ? 'bg-emerald-500' : 'bg-amber-500'}`} />
            {connection.connected ? (connection.selectedModel ? connection.selectedModel.slice(0,28) : 'Connected') : 'Not connected'}
          </div>
          {needsDocker && (dockerReady ? <Badge variant="success">✓ Docker ready</Badge> : <Badge variant="warning">🐳 Docker required</Badge>)}
          {needsDockerPartial && <Badge variant="warning" title="Only some questions need Docker — the rest run without it">◐ Docker · partial</Badge>}
          {needsVision && <Badge variant="secondary" title="Requires a vision-capable model">👁 Vision</Badge>}
          {modelQuant && <Badge variant="outline" className="hidden sm:inline-flex text-xs font-mono" title="Quantization reported by the provider">{modelQuant}</Badge>}
          <span className="hidden sm:inline text-xs font-mono text-muted-foreground border px-2 py-1 rounded-full bg-card" title={modelQuant ? `${modelQuant} · context in use` : 'Context in use'}>ctx {contextWindow}</span>
        </div>
        <Badge variant="soft" className="text-[11px]">{planLabel}</Badge>
      </div>

      {/* workbench: picker on the left, live mission control on the right */}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_minmax(340px,420px)] gap-5 items-start mt-5">
        <div className="space-y-5 min-w-0">
          <RunPlanCard composer={composer} queue={queue} runMsg={runMsg} />
        </div>

        <MissionControl composer={composer} queue={queue} batch={batch} />
      </div>
    </div>
  )
}
