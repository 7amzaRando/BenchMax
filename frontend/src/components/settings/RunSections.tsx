import type { Settings } from '@/lib/context'
import { Hint } from '@/components/ui/hint'
import { Row, Section, inputCls, type SettingsPatch } from './primitives'

export function RunDefaultsSection({ settings, set }: { settings: Settings; set: (p: SettingsPatch) => void }) {
  const rd = settings.runDefaults
  return (
    <Section id="run-defaults" title="Run defaults" desc="Starting values for every new run. You can still override them per run on the Run tab.">
      <div className="grid sm:grid-cols-2 gap-4">
        <Row label="Temperature" hint="Applied only when Use custom temperature is on — otherwise the model default is used.">
          <div className="flex items-center gap-3">
            <input
              type="range" min={0} max={1} step={0.05} value={rd.temperature}
              onChange={e => set({ runDefaults: { temperature: parseFloat(e.target.value) } })}
              className="flex-1" aria-label="Default temperature"
            />
            <span className="text-xs font-mono w-10 text-right">{rd.temperature.toFixed(2)}</span>
          </div>
          <label className="mt-2 flex items-center gap-2 text-xs">
            <input type="checkbox" checked={rd.useCustomTemp} onChange={e => set({ runDefaults: { useCustomTemp: e.target.checked } })} />
            Use custom temperature
          </label>
        </Row>
        <Row label="Max tokens" hint="Upper bound per model answer.">
          <input
            type="number" min={256} max={131072} step={256} value={rd.maxTokens}
            onChange={e => set({ runDefaults: { maxTokens: Math.max(256, parseInt(e.target.value) || 8192) } })}
            className={inputCls} aria-label="Default max tokens"
          />
        </Row>
      </div>
      <Row label="System prompt" hint="Sent with every run unless you change it on the Run tab.">
        <textarea
          value={rd.systemPrompt} rows={2}
          onChange={e => set({ runDefaults: { systemPrompt: e.target.value } })}
          className={`${inputCls} h-auto py-2`} aria-label="Default system prompt"
        />
      </Row>
      <div className="grid sm:grid-cols-3 gap-4">
        <label className="flex items-center gap-2 text-xs">
          <input type="checkbox" checked={rd.quickTest} onChange={e => set({ runDefaults: { quickTest: e.target.checked } })} />
          Quick test by default
        </label>
        <label className="flex items-center gap-2 text-xs">
          <input type="checkbox" checked={rd.disableRepDetection} onChange={e => set({ runDefaults: { disableRepDetection: e.target.checked } })} />
          Disable loop detection
        </label>
        <label className="flex items-center gap-2 text-xs">
          <input type="checkbox" checked={rd.aiderAutoLint ?? true} onChange={e => set({ runDefaults: { aiderAutoLint: e.target.checked } })} />
          Aider auto-lint default<Hint text="Only applies to Aider Polyglot (Native): whether to run C++ tree-sitter syntax checks (lint) after edits by default. Toggle ON to match upstream Aider Polyglot; OFF for macro-heavy C++ that triggers false lint errors." />
        </label>
        <Row label="NIAHS / RULER context length">
          <input
            type="number" min={1000} max={250000} step={1000} value={rd.contextLength}
            onChange={e => set({ runDefaults: { contextLength: Math.min(250000, Math.max(1000, parseInt(e.target.value) || 65536)) } })}
            className={inputCls} aria-label="Default NIAHS / RULER context length"
          />
        </Row>
      </div>
    </Section>
  )
}

export function ResilienceSection({ settings, set }: { settings: Settings; set: (p: SettingsPatch) => void }) {
  const rd = settings.runDefaults
  return (
    <Section id="resilience" title="Connection resilience" desc="How BenchMax handles a model that goes quiet mid-answer. Stored with every new run — the server clamps out-of-range values.">
      <div className="grid sm:grid-cols-2 gap-4">
        <Row label={`Stream timeout — ${rd.streamTimeout}s`} hint="Max silence from the model before a sample is declared stalled (30s–60min). Long-context models need more.">
          <input
            type="range" min={30} max={3600} step={30} value={rd.streamTimeout}
            onChange={e => set({ runDefaults: { streamTimeout: parseInt(e.target.value) || 300 } })}
            className="w-full" aria-label="Default stream timeout"
          />
        </Row>
        <Row label={`Stream retries — ${rd.streamRetries}`} hint="Extra attempts per stalled stream before the sample is skipped (0–5).">
          <input
            type="range" min={0} max={5} step={1} value={rd.streamRetries}
            onChange={e => set({ runDefaults: { streamRetries: parseInt(e.target.value) || 1 } })}
            className="w-full" aria-label="Default stream retries"
          />
        </Row>
      </div>
    </Section>
  )
}

export function LiveUpdatesSection({ settings, set }: { settings: Settings; set: (p: SettingsPatch) => void }) {
  return (
    <Section id="live-updates" title="Live updates" desc="How often the dashboard refreshes. Lower is livelier; higher saves CPU and database load. Applies instantly.">
      <div className="grid sm:grid-cols-3 gap-4">
        <Row label={`Run progress — ${settings.runPollMs / 1000}s`} hint="Fallback when streaming is unavailable.">
          <input
            type="range" min={1000} max={10000} step={1000} value={settings.runPollMs}
            onChange={e => set({ runPollMs: parseInt(e.target.value) || 3000 })}
            className="w-full" aria-label="Run poll interval"
          />
        </Row>
        <Row label={`Hardware telemetry — ${settings.hardwarePollMs / 1000}s`} hint="CPU/RAM/GPU gauges and history.">
          <input
            type="range" min={1000} max={30000} step={1000} value={settings.hardwarePollMs}
            onChange={e => set({ hardwarePollMs: parseInt(e.target.value) || 3000 })}
            className="w-full" aria-label="Hardware poll interval"
          />
        </Row>
        <Row label={`Server health — ${settings.healthPollMs / 1000}s`} hint="Online/offline pill in the footer.">
          <input
            type="range" min={15000} max={120000} step={15000} value={settings.healthPollMs}
            onChange={e => set({ healthPollMs: parseInt(e.target.value) || 30000 })}
            className="w-full" aria-label="Health check interval"
          />
        </Row>
      </div>
      <Row label="Default export format" hint="Used by one-click exports across History and Leaderboard.">
        <select
          value={settings.exportFormat}
          onChange={e => set({ exportFormat: e.target.value as 'CSV' | 'JSON' | 'XLSX' })}
          className={`${inputCls} max-w-[220px]`} aria-label="Default export format"
        >
          <option value="CSV">CSV</option>
          <option value="JSON">JSON</option>
          <option value="XLSX">Excel</option>
        </select>
      </Row>
      <div>
        <label className="flex items-center gap-2 text-xs">
          <input
            type="checkbox" checked={settings.notifyOnRunComplete}
            onChange={e => {
              const on = e.target.checked
              set({ notifyOnRunComplete: on })
              if (on) {
                try {
                  if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
                    void Notification.requestPermission()
                  }
                } catch { /* permission prompt unavailable — in-app toast still works */ }
              }
            }}
          />
          Notify when a run finishes<Hint text="Desktop notification if permission was granted, plus an in-app toast." />
        </label>
      </div>
    </Section>
  )
}
