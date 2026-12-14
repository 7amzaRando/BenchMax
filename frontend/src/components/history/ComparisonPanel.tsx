import type { ComparisonResult, ComparisonRow } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import type { ExportFormatValue } from '@/components/ui/export-format-select'
import { REDUCED_MOTION } from '@/lib/motion'
import { BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, Legend } from 'recharts'
import { accuracyTone, fmtMetric, intMetric } from './format'

export interface ComparisonPanelProps {
  compareIds: string
  onCompareIdsChange: (value: string) => void
  onCompare: () => void
  comparison: ComparisonResult | null
  comparisonData: ComparisonRow[] | null
  exportFormat: ExportFormatValue
  onExport: () => void
}

/** Cross-run comparison: merged table + per-run accuracy/tokens/latency charts. */
export function ComparisonPanel({ compareIds, onCompareIdsChange, onCompare, comparison, comparisonData, exportFormat, onExport }: ComparisonPanelProps) {
  return (
    <Card>
      <CardHeader><CardTitle className="text-sm">Cross-run comparison</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <div className="flex gap-2">
          <Input placeholder="Run IDs, e.g. 1,2,3" value={compareIds} onChange={e=>onCompareIdsChange(e.target.value)} className="h-8 text-xs" />
          <Button size="sm" onClick={onCompare}>Compare</Button>
          {compareIds.trim() && <Button variant="outline" size="sm" title={exportFormat === 'MD' ? 'Comparison export supports CSV/JSON/Excel only — exporting CSV' : undefined} onClick={onExport}>Export</Button>}
        </div>
        {comparison && comparisonData && (
            <div className="space-y-4">
              {comparisonData.length>0 && (
                <div className="overflow-auto rounded-lg border max-h-[320px]">
                  <table className="w-full text-xs whitespace-nowrap">
                    <thead className="bg-muted sticky top-0"><tr>{([
                      { h: 'Run', a: 'left' }, { h: 'Model', a: 'left' }, { h: 'Benchmark', a: 'left' }, { h: 'Status', a: 'left' },
                      { h: 'Acc %', a: 'right' }, { h: 'Corr/Total', a: 'right' }, { h: 'Avg TPS', a: 'right' }, { h: 'TTFT (s)', a: 'right' },
                      { h: 'Prompt TPS', a: 'right' }, { h: 'Thinking', a: 'right' }, { h: 'Response', a: 'right' }, { h: 'Total Tokens', a: 'right' },
                      { h: 'Avg Tok/Sample', a: 'right' }, { h: 'Med Tok/Sample', a: 'right' }, { h: 'Skipped', a: 'right' },
                    ] as { h: string; a: 'left' | 'right' }[]).map(({ h, a }) => <th key={h} className={`p-2 font-semibold ${a === 'right' ? 'text-right' : 'text-left'}`}>{h}</th>)}</tr></thead>
                    <tbody className="divide-y">{comparisonData.map((r, i) => (
                      <tr key={r['Run ID'] ?? i} className="hover:bg-muted/40">
                        <td className="p-2 font-mono">#{r['Run ID'] ?? '—'}</td>
                        <td className="p-2 max-w-[150px] truncate" title={r.Model}>{r.Model}</td>
                        <td className="p-2 max-w-[150px] truncate" title={r.Benchmark}>{r.Benchmark}</td>
                        <td className="p-2">{r.Status ?? '—'}</td>
                        <td className={`p-2 font-semibold text-right tabular-nums ${accuracyTone(`${fmtMetric(r.Accuracy, 2)}%`)}`}>{fmtMetric(r.Accuracy, 2) === '—' ? '—' : `${fmtMetric(r.Accuracy, 2)}%`}</td>
                        <td className="p-2 font-mono text-right tabular-nums">{r.Correct ?? '—'} / {r.Total ?? '—'}</td>
                        <td className="p-2 font-mono text-right tabular-nums">{fmtMetric(r['Avg TPS'])}</td>
                        <td className="p-2 font-mono text-right tabular-nums">{fmtMetric(r['Avg TTFT (s)'], 3)}</td>
                        <td className="p-2 font-mono text-right tabular-nums">{fmtMetric(r['Avg Prompt TPS (t/s)'])}</td>
                        <td className="p-2 font-mono text-right tabular-nums">{intMetric(r.Thinking)}</td>
                        <td className="p-2 font-mono text-right tabular-nums">{intMetric(r.Response)}</td>
                        <td className="p-2 font-mono text-right tabular-nums">{intMetric(r['Total Tokens'])}</td>
                        <td className="p-2 font-mono text-right tabular-nums">{fmtMetric(r['Avg Tokens/Sample'])}</td>
                        <td className="p-2 font-mono text-right tabular-nums">{fmtMetric(r['Median Tokens/Sample'])}</td>
                        <td className="p-2 font-mono text-right tabular-nums">{r.Skipped ?? 0}</td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
              )}
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {comparison.accuracy?.length>0 && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Accuracy</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Accuracy per run in comparison"><ResponsiveContainer width="100%" height="100%"><BarChart data={comparison.accuracy}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Run" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} domain={[0,100]} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Accuracy" name="Accuracy %" fill="var(--chart-accuracy)" /></BarChart></ResponsiveContainer></CardContent></Card>}
                {comparison.tokens?.length>0 && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Tokens / sample</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Average and median tokens per sample per run"><ResponsiveContainer width="100%" height="100%"><BarChart data={comparison.tokens}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Run" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Legend /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Avg Tokens/Sample" name="Avg" fill="var(--chart-tokens)" /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Median Tokens/Sample" name="Median" fill="var(--chart-thinking)" /></BarChart></ResponsiveContainer></CardContent></Card>}
                {comparison.latency?.length>0 && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Speed (avg TPS)</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Average tokens per second per run"><ResponsiveContainer width="100%" height="100%"><BarChart data={comparison.latency}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Run" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Avg TPS" fill="var(--chart-latency-tps)" /></BarChart></ResponsiveContainer></CardContent></Card>}
                {comparison.latency?.length>0 && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Time to first token</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Average time to first token per run"><ResponsiveContainer width="100%" height="100%"><BarChart data={comparison.latency}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Run" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Avg TTFT (s)" name="Avg TTFT (s)" fill="var(--chart-latency-ttft)" /></BarChart></ResponsiveContainer></CardContent></Card>}
              </div>
            </div>
        )}
      </CardContent>
    </Card>
  )
}
