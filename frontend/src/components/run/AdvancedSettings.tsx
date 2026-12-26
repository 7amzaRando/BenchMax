import { Hint } from '@/components/ui/hint'
import type { RunComposerController } from './useRunComposer'

/** Collapsible advanced run settings (sampling, context, streaming). */
export function AdvancedSettings({ composer }: { composer: RunComposerController }) {
  const {
    showAdvanced, setShowAdvanced, useCustomTemp, setUseCustomTemp, temperature, setTemperature,
    maxTokens, setMaxTokens, contextLength, setContextLength, disableRepDetection, setDisableRepDetection,
    streamTimeout, setStreamTimeout, streamRetries, setStreamRetries, systemPrompt, setSystemPrompt,
    pauseOnNoAnswer, setPauseOnNoAnswer, aiderAutoLint, setAiderAutoLint, selBenchMeta,
  } = composer
  const isAiderNative = selBenchMeta?.name === 'Aider Polyglot (Native)'
  return (
    <div className="border-t pt-4">
      <button onClick={()=>setShowAdvanced(!showAdvanced)} className="text-xs font-semibold text-primary hover:underline flex items-center gap-1.5">
        <span className="text-[10px]">{showAdvanced ? '▾' : '▸'}</span> {showAdvanced ? 'Hide' : 'Show'} advanced settings
      </button>
      {showAdvanced && (
        <div className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-5 p-4 rounded-xl border bg-muted/30">
          <div className="space-y-4">
            <div className="space-y-2">
              <label className="flex items-center gap-2 text-xs font-semibold">
                <input type="checkbox" checked={useCustomTemp} onChange={e=>setUseCustomTemp(e.target.checked)} className="rounded" />
                Custom temperature
              </label>
              {useCustomTemp ? (
                <div className="pl-6 space-y-1">
                  <div className="flex justify-between text-xs text-muted-foreground"><span>Temperature</span><span className="font-mono">{temperature.toFixed(2)}</span></div>
                  <input type="range" min={0} max={1} step={0.05} value={temperature} onChange={e=>setTemperature(parseFloat(e.target.value))} className="w-full accent-[var(--primary)]" />
                  <div className="flex justify-between text-[11px] text-muted-foreground font-mono"><span>0.0</span><span>1.0</span></div>
                </div>
              ) : <p className="pl-6 text-xs text-muted-foreground">Uses model default (recommended).</p>}
            </div>
            <div className="space-y-1.5">
              <div className="flex justify-between text-xs font-semibold"><span>Max tokens</span><span className="font-mono text-muted-foreground">{maxTokens.toLocaleString()}</span></div>
              <input type="range" min={256} max={32768} step={256} value={maxTokens} onChange={e=>setMaxTokens(parseInt(e.target.value))} className="w-full accent-[var(--primary)]" />
              <div className="flex justify-between text-[11px] text-muted-foreground font-mono"><span>256</span><span>32K</span></div>
            </div>
          </div>
          <div className="space-y-4">
            <div className="space-y-1.5">
              <div className="flex justify-between text-xs font-semibold"><span>Context length (NIAHS / RULER)</span><span className="font-mono text-muted-foreground">{contextLength.toLocaleString()}</span></div>
              <input type="range" min={1024} max={250000} step={1024} value={contextLength} onChange={e=>setContextLength(parseInt(e.target.value))} className="w-full accent-[var(--primary)]" />
              <div className="flex justify-between text-[11px] text-muted-foreground font-mono"><span>1K</span><span>250K</span></div>
            </div>
            <label className="flex items-start gap-2 text-xs text-muted-foreground cursor-pointer">
              <input type="checkbox" checked={disableRepDetection} onChange={e=>setDisableRepDetection(e.target.checked)} className="rounded mt-0.5" />
              <span>Disable loop detection <span className="text-amber-600">(loops waste tokens)</span></span>
            </label>
            <label className="flex items-start gap-2 text-xs text-muted-foreground cursor-pointer">
              <input type="checkbox" checked={pauseOnNoAnswer} onChange={e=>setPauseOnNoAnswer(e.target.checked)} className="rounded mt-0.5" />
              <span>Pause when most answers are cut off
                <Hint text="Reasoning models can spend the whole max-tokens budget thinking and never answer. When at least half of the first samples have no final answer, the run pauses so you can raise the budget and resume. The warning is always shown; this only adds the automatic pause." />
              </span>
            </label>
            {isAiderNative && (
              <label className="flex items-start gap-2 text-xs text-muted-foreground cursor-pointer">
                <input type="checkbox" checked={aiderAutoLint} onChange={e=>setAiderAutoLint(e.target.checked)} className="rounded mt-0.5" />
                <span>Aider auto-lint{aiderAutoLint ? '' : ' <span className="text-amber-600">(deviates from upstream)</span>'} <Hint text="Upstream Aider Polyglot runs C++ tree-sitter syntax checks (lint) automatically after edits. Turn this OFF to deviate from upstream Polyglot — useful for macro-heavy C++ where tree-sitter reports false lint errors." /></span>
              </label>
            )}
            <div className="space-y-1.5">
              <div className="flex justify-between text-xs font-semibold"><span>Stream timeout<Hint text="Max silence from the model before a sample is declared stalled. Long-context models need more." /></span><span className="font-mono text-muted-foreground">{streamTimeout}s</span></div>
              <input type="range" min={30} max={3600} step={30} value={streamTimeout} onChange={e=>setStreamTimeout(parseInt(e.target.value))} className="w-full accent-[var(--primary)]" aria-label="Stream timeout seconds" />
              <div className="flex justify-between text-[11px] text-muted-foreground font-mono"><span>30s</span><span>60m</span></div>
            </div>
            <div className="space-y-1.5">
              <div className="flex justify-between text-xs font-semibold"><span>Stream retries</span><span className="font-mono text-muted-foreground">{streamRetries}</span></div>
              <input type="range" min={0} max={5} step={1} value={streamRetries} onChange={e=>setStreamRetries(parseInt(e.target.value))} className="w-full accent-[var(--primary)]" aria-label="Stream retries" />
              <div className="flex justify-between text-[11px] text-muted-foreground font-mono"><span>0</span><span>5</span></div>
            </div>
          </div>
          <div className="md:col-span-2 space-y-1.5">
            <label className="text-xs font-semibold">System prompt</label>
            <textarea className="w-full h-20 rounded-lg border bg-card p-3 text-xs font-mono resize-none focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary/40" value={systemPrompt} onChange={e=>setSystemPrompt(e.target.value)} placeholder="System instructions…" />
          </div>
        </div>
      )}
    </div>
  )
}
