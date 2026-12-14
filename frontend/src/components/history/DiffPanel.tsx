import * as api from '@/lib/api'
import DOMPurify from 'dompurify'
import { Button } from '@/components/ui/button'

export interface DiffPanelProps {
  samples?: api.RunSample[]
  selectedTask: string
  onTaskChange: (task: string) => void
  onGenerate: () => void
  diffBusy: boolean
  diffHtml: string
  diffAttempted: boolean
  onClose: () => void
}

/** Task picker + sanitized diff view for the selected sample. */
export function DiffPanel({ samples, selectedTask, onTaskChange, onGenerate, diffBusy, diffHtml, diffAttempted, onClose }: DiffPanelProps) {
  return (
    <>
      {samples && samples.length>0 && (
        <div className="flex gap-2 items-end">
          <div className="flex-1">
            <label htmlFor="diff-task-select" className="text-xs text-muted-foreground mb-1 block">Task for diff & conversation</label>
            <select id="diff-task-select" aria-label="Task for diff & conversation" className="w-full h-8 rounded-lg border bg-card px-2 text-xs" value={selectedTask} onChange={e=>onTaskChange(e.target.value)}>
              {samples.map((s, i)=>{ const tid=api.sampleTask(s); const mark=s.Correct==='✅'?'✅':'❌'; return <option key={`${i}-${tid}`} value={tid}>{mark} {tid || '— (no task id)'}</option>})}
            </select>
          </div>
          <Button size="sm" onClick={onGenerate} disabled={!selectedTask} loading={diffBusy} loadingText="Generating…" title={!selectedTask ? 'Select a task with a task ID first' : 'Generate diff'}>Generate diff</Button>
        </div>
      )}

      {diffHtml && (
        <div className="rounded-lg border overflow-hidden">
          <div className="flex items-center justify-between px-3 py-2 bg-muted/50 border-b"><span className="text-xs font-semibold">Diff</span><button onClick={onClose} className="text-xs text-muted-foreground hover:text-foreground px-2 py-1 rounded hover:bg-muted">Close</button></div>
          <div className="p-3 overflow-auto max-h-[520px] text-xs" dangerouslySetInnerHTML={{ __html: DOMPurify.sanitize(diffHtml) }} />
        </div>
      )}
      {diffAttempted && !diffHtml && (
        <div role="status" className="rounded-lg border border-dashed px-3 py-2 text-xs text-muted-foreground">
          No diff available for “{selectedTask || '—'}”.
        </div>
      )}
    </>
  )
}
