import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { ModelPicker } from './ModelPicker'
import { BenchmarkPicker } from './BenchmarkPicker'
import { AdvancedSettings } from './AdvancedSettings'
import { RunNotesField } from './RunNotesField'
import { RunActions } from './RunActions'
import { RunDialogs } from './RunDialogs'
import type { RunComposerController } from './useRunComposer'
import type { ModelQueueController } from './useModelQueue'

/** Left workbench card: the whole run plan (pickers, toggles, settings, actions). */
export function RunPlanCard({ composer, queue, runMsg }: { composer: RunComposerController; queue: ModelQueueController; runMsg: string }) {
  const { selBenchMeta, quickTest, setQuickTest, loadModels, setLoadModels, selectedModels } = composer
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-[14px]">Run plan</CardTitle>
        <CardDescription>
          Pick one or more models and one or more benchmarks. Execution follows the selection:
          one of each runs directly, many benchmarks run as a batch, many models run as a
          load → run → unload queue.
          {selBenchMeta ? ` First benchmark: ${selBenchMeta.category} · ${selBenchMeta.samples.toLocaleString()} samples.` : null}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-5">
        <div className="grid grid-cols-1 lg:grid-cols-[360px_1fr] gap-5">
          <ModelPicker composer={composer} />
          <BenchmarkPicker composer={composer} />
        </div>

        {/* run-wide toggles (shared by all execution shapes) */}
        <div className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg border bg-muted/30 px-3 py-2">
          <label className="flex items-center gap-2 text-xs text-muted-foreground cursor-pointer">
            <input type="checkbox" checked={quickTest} onChange={e=>setQuickTest(e.target.checked)} className="rounded" />
            Quick test — 5 samples per benchmark
          </label>
          <label className="flex items-center gap-2 text-xs text-muted-foreground cursor-pointer" title="Load each selected model, run every benchmark, then unload it. Automatically used when more than one model is selected.">
            <input type="checkbox" checked={loadModels || selectedModels.length > 1} onChange={e=>setLoadModels(e.target.checked)} disabled={selectedModels.length > 1} className="rounded" />
            Load models before running <span className="text-[10px] opacity-70">(unload after)</span>
          </label>
        </div>

        <RunNotesField value={composer.runNotes} onChange={composer.setRunNotes} />

        <AdvancedSettings composer={composer} />

        <RunActions composer={composer} queue={queue} runMsg={runMsg} />

        <RunDialogs composer={composer} queue={queue} />
      </CardContent>
    </Card>
  )
}
