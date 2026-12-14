import type { BatchSummary } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'

export interface BatchSummaryPanelProps {
  batchId: string
  onBatchIdChange: (value: string) => void
  onLoad: () => void
  summary: BatchSummary | null
}

/** Batch-id input + the batch summary table (deep-linkable via #batch-summary). */
export function BatchSummaryPanel({ batchId, onBatchIdChange, onLoad, summary }: BatchSummaryPanelProps) {
  return (
    <Card>
      <CardHeader id="batch-summary"><CardTitle className="text-sm">Batch summary</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <div className="flex gap-2">
          <Input placeholder="Batch ID (or click “batch” on a run above)" value={batchId} onChange={e=>onBatchIdChange(e.target.value)} className="h-8 text-xs" />
          <Button size="sm" onClick={onLoad}>Load</Button>
        </div>
        {summary && (
          <div className="overflow-auto rounded-lg border max-h-[320px]">
            <table className="w-full text-xs">
              <thead className="bg-muted sticky top-0"><tr>{Array.isArray(summary.summary) && summary.summary.length>0 && Object.keys(summary.summary[0] as Record<string,unknown>).map(k=><th key={k} className="p-2 text-left font-semibold">{k}</th>)}</tr></thead>
              <tbody className="divide-y">{Array.isArray(summary.summary) && summary.summary.map((r:unknown,i:number)=>{ const row=r as Record<string,unknown>; return <tr key={i} className="hover:bg-muted/40">{Object.values(row).map((v:unknown,j:number)=><td key={j} className="p-2 font-mono">{String(v ?? '—')}</td>)}</tr>})}</tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
