import type { RunComposerController } from './useRunComposer'
import type { ModelQueueController } from './useModelQueue'
import type { BatchProgressController } from './useBatchProgress'
import { QueueStatusCard } from './QueueStatusCard'
import { LiveProgressCard } from './LiveProgressCard'
import { BatchProgressCard } from './BatchProgressCard'

/** Right column: queue, live run progress and batch ETA — sticky on wide screens. */
export function MissionControl({ composer, queue, batch }: { composer: RunComposerController; queue: ModelQueueController; batch: BatchProgressController }) {
  return (
    <aside className="space-y-5 min-w-0 xl:sticky xl:top-[4.5rem]" aria-label="Run status">
      <QueueStatusCard queue={queue} />
      <LiveProgressCard composer={composer} />
      <BatchProgressCard batch={batch} />
    </aside>
  )
}
