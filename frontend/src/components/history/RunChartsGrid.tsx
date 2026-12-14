import type * as api from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import ChartEmpty from '@/components/ui/chart-empty'
import { REDUCED_MOTION } from '@/lib/motion'
import { BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, Cell, ReferenceLine } from 'recharts'

export interface RunChartsGridProps {
  runDetails: api.RunDetails
  tokenStats: { avgTotal: number; avgThink: number; avgResp: number }
  ttftAvg: number
  tpsAvg: number
  depthData: { Depth: string; Accuracy: number; Total: number }[]
}

/** Token / TTFT / TPS / category / NIAHS-depth charts for the selected run. */
export function RunChartsGrid({ runDetails, tokenStats, ttftAvg, tpsAvg, depthData }: RunChartsGridProps) {
  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
      {runDetails.token_chart?.length>0 ? (
        <Card><CardHeader className="pb-2"><CardTitle className="text-sm flex flex-wrap items-center gap-2">Token distribution <Badge variant="outline" className="font-mono text-[11px]">avg {tokenStats.avgTotal.toFixed(1)}</Badge><span className="text-[11px] text-muted-foreground font-normal">think {tokenStats.avgThink.toFixed(0)} · resp {tokenStats.avgResp.toFixed(0)}</span></CardTitle></CardHeader>
          <CardContent className="h-64" role="img" aria-label="Token distribution per sample, Thinking and Response stacked"><ResponsiveContainer width="100%" height="100%"><BarChart data={runDetails.token_chart} margin={{ bottom:40 }}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Sample" hide /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Thinking" fill="var(--chart-thinking)" stackId="a" /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Response" fill="var(--chart-response)" stackId="a" /><ReferenceLine y={tokenStats.avgTotal} stroke="var(--chart-accuracy)" strokeDasharray="4 4" /></BarChart></ResponsiveContainer></CardContent>
        </Card>
      ) : <Card><CardHeader><CardTitle className="text-sm">Token distribution</CardTitle></CardHeader><CardContent className="h-64"><ChartEmpty message="No samples yet" className="h-full" /></CardContent></Card>}

      {runDetails.ttft_histogram?.length>0 ? (
        <Card><CardHeader className="pb-2"><CardTitle className="text-sm flex items-center gap-2">TTFT histogram <Badge variant="outline" className="font-mono text-[11px]">avg {ttftAvg.toFixed(3)}s</Badge></CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Time to first token histogram"><ResponsiveContainer width="100%" height="100%"><BarChart data={runDetails.ttft_histogram}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="TTFT Range (s)" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Count" fill="var(--chart-ttft)" /></BarChart></ResponsiveContainer></CardContent></Card>
      ) : <Card><CardHeader><CardTitle className="text-sm">TTFT histogram</CardTitle></CardHeader><CardContent className="h-64"><ChartEmpty message="No samples yet" className="h-full" /></CardContent></Card>}

      {runDetails.tps_histogram?.length>0 ? (
        <Card><CardHeader className="pb-2"><CardTitle className="text-sm flex items-center gap-2">TPS histogram <Badge variant="outline" className="font-mono text-[11px]">avg {tpsAvg.toFixed(1)} tok/s</Badge></CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Tokens per second histogram"><ResponsiveContainer width="100%" height="100%"><BarChart data={runDetails.tps_histogram}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="TPS Range" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Count" fill="var(--chart-tps)" /></BarChart></ResponsiveContainer></CardContent></Card>
      ) : <Card><CardHeader><CardTitle className="text-sm">TPS histogram</CardTitle></CardHeader><CardContent className="h-64"><ChartEmpty message="No samples yet" className="h-full" /></CardContent></Card>}

      {runDetails.category_chart?.length>0 ? (
        <Card><CardHeader><CardTitle className="text-sm">Category scores</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="Accuracy by category"><ResponsiveContainer width="100%" height="100%"><BarChart data={runDetails.category_chart}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Category" stroke="var(--chart-axis)" fontSize={11} /><YAxis stroke="var(--chart-axis)" fontSize={11} /><Tooltip /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Accuracy" fill="var(--chart-category)" /></BarChart></ResponsiveContainer></CardContent></Card>
      ) : <Card><CardHeader><CardTitle className="text-sm">Category scores</CardTitle></CardHeader><CardContent className="h-64"><ChartEmpty message="Single-category benchmark" className="h-full" /></CardContent></Card>}

      {depthData.length>0 && (
        <Card><CardHeader><CardTitle className="text-sm">NIAHS — success by depth</CardTitle></CardHeader><CardContent className="h-64" role="img" aria-label="NIAHS success rate by haystack depth"><ResponsiveContainer width="100%" height="100%"><BarChart data={depthData}><CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" /><XAxis dataKey="Depth" stroke="var(--chart-axis)" /><YAxis stroke="var(--chart-axis)" domain={[0,100]} /><Tooltip formatter={(v)=>`${v}%`} /><Bar isAnimationActive={!REDUCED_MOTION} dataKey="Accuracy">{depthData.map((d,i)=><Cell key={i} fill={d.Accuracy>=80?'var(--success)':d.Accuracy>=50?'var(--warning)':'var(--danger)'} />)}</Bar></BarChart></ResponsiveContainer></CardContent></Card>
      )}
    </div>
  )
}
