export interface HistoryStats {
  total_runs: number
  completed_runs: number
  total_tokens_generated: number
  benchmarks_run: string[]
  models_tested: string[]
  best_accuracy: { model: string; benchmark: string; accuracy: number | string; run_id: number | string }
}

/** Compact stats strip above the runs list (label + number on one line). */
export function HistoryStatsStrip({ stats }: { stats: HistoryStats }) {
  return (
    <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2">
      {[
        { label:'Total runs', value: stats.total_runs, title: `${stats.total_runs} runs match the current filter` },
        { label:'Completed', value: stats.completed_runs, title: `${stats.completed_runs} completed runs` },
        { label:'Total tokens', value: (stats.total_tokens_generated||0).toLocaleString(), title: 'Generated tokens across the filtered runs' },
        { label:'Benchmarks', value: (stats.benchmarks_run||[]).length, title: (stats.benchmarks_run||[]).join(', ') || 'No benchmarks' },
        { label:'Models', value: (stats.models_tested||[]).length, title: (stats.models_tested||[]).join(', ') || 'No models' },
        { label:'Best accuracy', value: stats.best_accuracy?.accuracy==='—' ? '—' : `${stats.best_accuracy?.accuracy}%`, sub: stats.best_accuracy?.accuracy==='—' ? undefined : `#${stats.best_accuracy?.run_id} · ${stats.best_accuracy?.benchmark}`, title: stats.best_accuracy?.accuracy==='—' ? undefined : `Run #${stats.best_accuracy?.run_id} · ${stats.best_accuracy?.benchmark} · ${stats.best_accuracy?.model} (max over the filtered runs)` },
      ].map((s: { label: string; value: string | number; sub?: string; title?: string })=>(
        <div key={s.label} className="rounded-lg border bg-card px-3 py-2 min-w-0" title={s.title}>
          <div className="flex items-baseline justify-between gap-2">
            <span className="text-[10px] tracking-widest uppercase text-muted-foreground font-semibold truncate">{s.label}</span>
            <span className="font-mono text-sm font-semibold whitespace-nowrap">{s.value}</span>
          </div>
          {s.sub && <div className="text-[10px] text-muted-foreground truncate mt-0.5" title={s.sub}>{s.sub}</div>}
        </div>
      ))}
    </div>
  )
}
