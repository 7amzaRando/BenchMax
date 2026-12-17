import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import * as api from '@/lib/api'
import type { RunComposerController } from './useRunComposer'

/** Model checklist + ordered execution strip for the run plan. */
export function ModelPicker({ composer }: { composer: RunComposerController }) {
  const { connection, selectedModels, modelSearch, setModelSearch, toggleModel, selectAllModels, clearModels, moveModel, sortModelsAZ } = composer
  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <div className="text-[11px] font-semibold tracking-widest uppercase text-muted-foreground">Models</div>
        <span className="text-xs text-muted-foreground font-mono">{selectedModels.length} selected</span>
      </div>
      <div className="space-y-2">
        <Input placeholder="Filter models…" value={modelSearch} onChange={e=>setModelSearch(e.target.value)} className="h-8 text-xs" />
        <div className="max-h-[220px] overflow-auto rounded-lg border divide-y bg-card">
          {(modelSearch ? connection.models.filter(m=>m.toLowerCase().includes(modelSearch.toLowerCase())) : connection.models).map(m=>{
            const q = api.modelQuantization(connection.metadata?.[m])
            return (
              <label key={m} className={`flex items-center gap-2 px-3 py-2 text-xs cursor-pointer ${selectedModels.includes(m) ? 'bg-primary/10' : 'hover:bg-muted/50'}`}>
                <input type="checkbox" checked={selectedModels.includes(m)} onChange={e=>toggleModel(m, e.target.checked)} className="rounded" />
                <span className="truncate font-mono">{m}</span>
                {q && <span className="ml-auto text-[10px] font-mono text-muted-foreground" title="Quantization">{q}</span>}
              </label>
            )
          })}
          {!connection.models.length && <div className="text-xs text-muted-foreground p-4 text-center">No models — connect first</div>}
        </div>
        <div className="flex gap-2">
          <Button variant="outline" size="xs" className="flex-1" onClick={selectAllModels}>Select all</Button>
          <Button variant="outline" size="xs" className="flex-1" onClick={clearModels}>Clear</Button>
        </div>
      </div>
      {selectedModels.length > 0 && (
        <div className="rounded-lg border border-dashed border-border bg-muted/30 px-2.5 py-2 space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <div className="text-[10px] font-semibold uppercase tracking-widest text-muted-foreground">Order of execution <span className="normal-case font-medium">— click ↑↓ to change</span></div>
            <button type="button" onClick={sortModelsAZ} className="text-[10px] font-semibold text-primary hover:underline whitespace-nowrap">Sort A–Z</button>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {selectedModels.map((name, i) => (
              <span key={name} className="inline-flex items-center gap-1 rounded-full border bg-card pl-1.5 pr-1 py-0.5 text-[10px] font-semibold">
                <span className="font-mono text-muted-foreground">{i + 1}.</span>
                <span className="max-w-[190px] truncate" title={name}>{name}</span>
                <button type="button" aria-label={`Move ${name} up`} disabled={i === 0} onClick={() => moveModel(i, -1)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↑</button>
                <button type="button" aria-label={`Move ${name} down`} disabled={i === selectedModels.length - 1} onClick={() => moveModel(i, 1)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↓</button>
                <button type="button" aria-label={`Remove ${name}`} onClick={() => toggleModel(name, false)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-red-600 hover:bg-muted">✕</button>
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
