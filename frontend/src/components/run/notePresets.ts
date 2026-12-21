/** Run-note presets: structured KV-cache / batch-size fields plus user presets.
 *
 * Notes are stored as one free-text string on the Run row (e.g.
 * "KV cache: Q8_0 · Batch size: 512") so History, exports and comparisons
 * already show them; these helpers keep the labelled fields consistent
 * (replacing a value instead of duplicating the label) without a schema change.
 */

export const KV_CACHE_OPTIONS = ['F16', 'Q8_0', 'Q4_0'] as const
export const BATCH_SIZE_OPTIONS = ['128', '256', '512', '1024', '2048'] as const

export const KV_CACHE_LABEL = 'KV cache'
export const BATCH_SIZE_LABEL = 'Batch size'

/** One-click combos for the setups people actually re-run side by side. */
export const BUILTIN_NOTE_PRESETS: { label: string; kvCache: string; batchSize: string }[] = [
  { label: 'KV Q8_0 · Batch 512', kvCache: 'Q8_0', batchSize: '512' },
  { label: 'KV F16 · Batch 512', kvCache: 'F16', batchSize: '512' },
  { label: 'KV Q4_0 · Batch 1024', kvCache: 'Q4_0', batchSize: '1024' },
]

const SEPARATOR = ' · '
const STORAGE_KEY = 'benchmax-note-presets'

/** Set `${label}: ${fieldValue}` in a notes string, replacing any existing
 *  segment with the same label and preserving everything else verbatim. */
export function upsertNoteField(notes: string, label: string, fieldValue: string): string {
  const value = fieldValue.trim()
  if (!value) return notes
  const segment = `${label}: ${value}`
  const prefix = `${label}:`
  const parts = notes.split(SEPARATOR).map(p => p.trim()).filter(Boolean)
  const idx = parts.findIndex(p => p.toLowerCase().startsWith(prefix.toLowerCase()))
  if (idx >= 0) parts[idx] = segment
  else parts.push(segment)
  return parts.join(SEPARATOR)
}

/** Append free text (a saved preset) unless it is already present. */
export function appendNoteText(notes: string, text: string): string {
  const addition = text.trim()
  if (!addition) return notes
  const current = notes.trim().replace(/·\s*$/, '').trim()
  if (!current) return addition
  if (current.toLowerCase().includes(addition.toLowerCase())) return current
  return `${current}${SEPARATOR}${addition}`
}

export interface NotePreset {
  label: string
  text: string
}

export function loadNotePresets(): NotePreset[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    const valid = parsed.filter(
      (p): p is NotePreset =>
        !!p && typeof p === 'object' && typeof (p as NotePreset).label === 'string'
        && typeof (p as NotePreset).text === 'string' && (p as NotePreset).label.trim() !== ''
        && (p as NotePreset).text.trim() !== '',
    )
    // Labels are React keys and the replace-by-label identity: keep the first.
    const seen = new Set<string>()
    return valid.filter(p => {
      const key = p.label.trim().toLowerCase()
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
  } catch {
    return []
  }
}

/** Persisted cap: keep the newest presets (upsert puts new ones first). */
export const MAX_NOTE_PRESETS = 20

export function saveNotePresets(presets: NotePreset[]): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(presets.slice(0, MAX_NOTE_PRESETS)))
  } catch {
    // Storage unavailable (private mode etc.) — presets just don't persist.
  }
}

/** Add (or replace, by label) a user preset; returns the new list. */
export function upsertNotePreset(presets: NotePreset[], label: string, text: string): NotePreset[] {
  const cleanLabel = label.trim()
  const cleanText = text.trim()
  if (!cleanLabel || !cleanText) return presets
  const rest = presets.filter(p => p.label.toLowerCase() !== cleanLabel.toLowerCase())
  // Cap in memory too: saving more than the persisted cap would show presets
  // that silently vanish on reload.
  return [{ label: cleanLabel, text: cleanText }, ...rest].slice(0, MAX_NOTE_PRESETS)
}
