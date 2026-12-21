import { useState } from 'react'
import { Button } from '@/components/ui/button'
import {
  BATCH_SIZE_LABEL, BATCH_SIZE_OPTIONS, BUILTIN_NOTE_PRESETS, KV_CACHE_LABEL, KV_CACHE_OPTIONS,
  appendNoteText, loadNotePresets, saveNotePresets, upsertNoteField, upsertNotePreset,
  type NotePreset,
} from './notePresets'

interface RunNotesFieldProps {
  value: string
  onChange: (value: string) => void
}

/**
 * Launch-time run notes with presets: structured KV-cache / batch-size
 * pickers (they maintain `Label: value` segments in the same free-text
 * notes) plus one-click combos and the user's own saved presets
 * (localStorage). Saved with every run in the plan and shown in History,
 * so runs of the same model under different settings stay comparable.
 */
export function RunNotesField({ value, onChange }: RunNotesFieldProps) {
  const [customPresets, setCustomPresets] = useState<NotePreset[]>(() => loadNotePresets())
  const [presetName, setPresetName] = useState('')

  const applyCombo = (kvCache: string, batchSize: string) =>
    onChange(upsertNoteField(upsertNoteField(value, KV_CACHE_LABEL, kvCache), BATCH_SIZE_LABEL, batchSize))

  const persistPresets = (presets: NotePreset[]) => {
    setCustomPresets(presets)
    saveNotePresets(presets)
  }

  const saveCurrentAsPreset = () => {
    const next = upsertNotePreset(customPresets, presetName, value)
    if (next === customPresets) return
    persistPresets(next)
    setPresetName('')
  }

  const selectClass = 'h-7 rounded border bg-card px-1.5 text-xs'

  return (
    <div className="space-y-2 rounded-lg border bg-muted/30 px-3 py-2.5">
      <div className="flex items-baseline justify-between gap-2">
        <label htmlFor="run-notes" className="text-xs font-semibold">Run notes</label>
        <span className="text-[10px] text-muted-foreground">
          Saved with every run in this plan — compare same-model runs in History (e.g. KV cache / batch size).
        </span>
      </div>

      <textarea
        id="run-notes"
        className="w-full h-14 rounded-lg border bg-card p-2 text-xs resize-none focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary/40"
        value={value}
        onChange={e => onChange(e.target.value)}
        placeholder="e.g. KV cache: Q8_0 · Batch size: 512"
        maxLength={2000}
      />

      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          KV cache
          <select
            aria-label="KV cache preset"
            className={selectClass}
            value=""
            onChange={e => { if (e.target.value) onChange(upsertNoteField(value, KV_CACHE_LABEL, e.target.value)) }}
          >
            <option value="">Pick…</option>
            {KV_CACHE_OPTIONS.map(o => <option key={o} value={o}>{o}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          Batch size
          <select
            aria-label="Batch size preset"
            className={selectClass}
            value=""
            onChange={e => { if (e.target.value) onChange(upsertNoteField(value, BATCH_SIZE_LABEL, e.target.value)) }}
          >
            <option value="">Pick…</option>
            {BATCH_SIZE_OPTIONS.map(o => <option key={o} value={o}>{o}</option>)}
          </select>
        </label>
        <span className="text-[10px] text-muted-foreground">Sets or replaces that field above.</span>
        {value && (
          <Button variant="ghost" size="xs" className="ml-auto text-muted-foreground" onClick={() => onChange('')}>
            Clear
          </Button>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-[10px] uppercase tracking-wider text-muted-foreground">Presets</span>
        {BUILTIN_NOTE_PRESETS.map(p => (
          <button
            key={p.label}
            type="button"
            className="rounded-full border bg-card px-2 py-0.5 text-[11px] hover:border-primary/50 hover:text-primary"
            title={`Set ${KV_CACHE_LABEL}: ${p.kvCache} and ${BATCH_SIZE_LABEL}: ${p.batchSize}`}
            onClick={() => applyCombo(p.kvCache, p.batchSize)}
          >
            {p.label}
          </button>
        ))}
        {customPresets.map(p => (
          <span key={p.label} className="inline-flex items-center rounded-full border bg-card text-[11px]">
            <button
              type="button"
              className="px-2 py-0.5 hover:text-primary"
              title={`Append preset: ${p.text}`}
              onClick={() => onChange(appendNoteText(value, p.text))}
            >
              {p.label}
            </button>
            <button
              type="button"
              className="pr-1.5 text-muted-foreground hover:text-red-600"
              aria-label={`Delete preset ${p.label}`}
              title={`Delete preset "${p.label}"`}
              onClick={() => persistPresets(customPresets.filter(x => x.label !== p.label))}
            >
              ×
            </button>
          </span>
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        <input
          aria-label="New preset name"
          className="h-7 flex-1 min-w-[140px] rounded border bg-card px-1.5 text-xs"
          value={presetName}
          onChange={e => setPresetName(e.target.value)}
          placeholder="Save current notes as a preset…"
          onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); saveCurrentAsPreset() } }}
        />
        <Button
          variant="outline" size="xs"
          disabled={!presetName.trim() || !value.trim()}
          onClick={saveCurrentAsPreset}
        >
          Save preset
        </Button>
      </div>
    </div>
  )
}
