import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import type { RunComposerController } from './useRunComposer'

/** Benchmark category pills, search, ordered selection strip and checklist. */
export function BenchmarkPicker({ composer }: { composer: RunComposerController }) {
  const {
    selectedBenchmarks, setSelectedBenchmarks, categories, categoryFilter, setCategoryFilter,
    benchSearch, setBenchSearch, moveBenchmark, sortBenchmarksAZ, filteredBenches, selBenchMeta,
  } = composer
  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <div className="text-[11px] font-semibold tracking-widest uppercase text-muted-foreground">Benchmarks</div>
        <span className="text-xs text-muted-foreground font-mono">{selectedBenchmarks.length} selected</span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {categories.map(cat=>(
          <button key={cat} onClick={()=>setCategoryFilter(cat)} className={`px-2.5 py-1 rounded-full text-[11px] font-semibold border ${categoryFilter===cat ? 'bg-primary text-white border-primary' : 'bg-card border-border text-muted-foreground hover:border-[var(--border-strong)] hover:text-foreground'}`}>{cat}</button>
        ))}
      </div>
      <Input placeholder="Search benchmarks…" value={benchSearch} onChange={e=>setBenchSearch(e.target.value)} className="h-8 text-xs" />
      {selectedBenchmarks.length > 0 && (
        <div className="rounded-lg border border-dashed border-border bg-muted/30 px-2.5 py-2 space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <div className="text-[10px] font-semibold uppercase tracking-widest text-muted-foreground">Order of execution <span className="normal-case font-medium">— click ↑↓ to change</span></div>
            <button type="button" onClick={sortBenchmarksAZ} className="text-[10px] font-semibold text-primary hover:underline whitespace-nowrap">Sort A–Z</button>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {selectedBenchmarks.map((name, i) => (
              <span key={name} className="inline-flex items-center gap-1 rounded-full border bg-card pl-1.5 pr-1 py-0.5 text-[10px] font-semibold">
                <span className="font-mono text-muted-foreground">{i + 1}.</span>
                <span className="max-w-[190px] truncate" title={name}>{name}</span>
                <button type="button" aria-label={`Move ${name} up`} disabled={i === 0} onClick={() => moveBenchmark(i, -1)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↑</button>
                <button type="button" aria-label={`Move ${name} down`} disabled={i === selectedBenchmarks.length - 1} onClick={() => moveBenchmark(i, 1)} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-30 disabled:pointer-events-none">↓</button>
                <button type="button" aria-label={`Remove ${name}`} onClick={() => setSelectedBenchmarks(p => p.filter(x => x !== name))} className="w-4 h-4 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-red-600 hover:bg-muted">✕</button>
              </span>
            ))}
          </div>
        </div>
      )}
      {selBenchMeta && (
        <div className="flex flex-wrap items-center gap-2 text-xs px-3 py-2 rounded-lg border bg-muted/40">
          <Badge variant="outline" className="text-[11px]">{selBenchMeta.category}</Badge>
          <span className="font-mono">{selBenchMeta.samples.toLocaleString()} samples</span>
          {selBenchMeta.docker && <Badge variant="warning" className="text-[11px]">Docker</Badge>}
          {!selBenchMeta.docker && selBenchMeta.docker_partial && <Badge variant="warning" className="text-[11px]" title="Only some questions need Docker — the rest run without it">Docker · partial</Badge>}
          {selBenchMeta.vision && <Badge variant="secondary" className="text-[11px]">Vision</Badge>}
          <span className="ml-auto text-muted-foreground truncate hidden sm:inline">{selBenchMeta.short}</span>
        </div>
      )}
      <div className="max-h-[260px] overflow-auto rounded-lg border divide-y bg-card">
        {filteredBenches.map(b=>{
          const checked = selectedBenchmarks.includes(b.name)
          return (
            <label key={b.name} className={`flex items-center gap-3 px-3 py-2 cursor-pointer ${checked? 'bg-primary/10' : 'hover:bg-muted/50'}`}>
              <input type="checkbox" checked={checked} onChange={e=> e.target.checked ? setSelectedBenchmarks(p=>[...p,b.name]) : setSelectedBenchmarks(p=>p.filter(x=>x!==b.name))} className="rounded" />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span className="text-xs font-semibold truncate">{b.name}</span>
                  <Badge variant="outline" className="text-[10px] hidden sm:inline-flex">{b.category}</Badge>
                  {b.docker && <span className="text-[11px]">🐳</span>}
                  {!b.docker && b.docker_partial && <span className="text-[11px]" title="Docker needed for some questions only">◐</span>}
                  {b.vision && <span className="text-[11px]" title="Requires a vision-capable model">👁</span>}
                </div>
                <div className="text-[11px] text-muted-foreground truncate">{b.short} · {b.samples.toLocaleString()}</div>
              </div>
            </label>
          )
        })}
        {!filteredBenches.length && <div className="text-xs text-muted-foreground p-4 text-center">No benchmarks match.</div>}
      </div>
    </div>
  )
}
