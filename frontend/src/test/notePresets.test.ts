import { describe, it, expect, beforeEach } from 'vitest'
import {
  MAX_NOTE_PRESETS, appendNoteText, loadNotePresets, saveNotePresets,
  upsertNoteField, upsertNotePreset, type NotePreset,
} from '@/components/run/notePresets'

describe('note preset helpers', () => {
  beforeEach(() => localStorage.clear())

  it('inserts a labelled field into empty and free-text notes', () => {
    expect(upsertNoteField('', 'KV cache', 'Q8_0')).toBe('KV cache: Q8_0')
    expect(upsertNoteField('baseline run', 'Batch size', '512')).toBe('baseline run · Batch size: 512')
  })

  it('replaces the same label instead of duplicating it, keeping other segments', () => {
    expect(upsertNoteField('KV cache: F16 · Batch size: 512', 'KV cache', 'Q8_0'))
      .toBe('KV cache: Q8_0 · Batch size: 512')
    expect(upsertNoteField('kv cache: F16', 'KV cache', 'Q4_0')).toBe('KV cache: Q4_0')
  })

  it('ignores empty field values', () => {
    expect(upsertNoteField('keep me', 'KV cache', '  ')).toBe('keep me')
  })

  it('appends preset text once and trims a trailing separator', () => {
    expect(appendNoteText('', 'GPU layers: 99')).toBe('GPU layers: 99')
    expect(appendNoteText('KV cache: Q8_0', 'GPU layers: 99')).toBe('KV cache: Q8_0 · GPU layers: 99')
    expect(appendNoteText('KV cache: Q8_0 · gpu layers: 99', 'GPU layers: 99')).toBe('KV cache: Q8_0 · gpu layers: 99')
  })

  it('round-trips custom presets through localStorage and replaces by label', () => {
    let presets = upsertNotePreset([], 'Fast', 'KV cache: Q8_0 · Batch size: 512')
    presets = upsertNotePreset(presets, 'fast', 'KV cache: F16')
    expect(presets).toEqual([{ label: 'fast', text: 'KV cache: F16' }])
    saveNotePresets(presets)
    expect(loadNotePresets()).toEqual(presets)
    localStorage.setItem('benchmax-note-presets', '{"not":"an array"}')
    expect(loadNotePresets()).toEqual([])
  })

  it('dedupes labels on load and caps presets at the persisted maximum', () => {
    localStorage.setItem('benchmax-note-presets', JSON.stringify([
      { label: 'A', text: 'first' }, { label: 'a', text: 'dup' }, { label: 'B', text: 'b' },
    ]))
    expect(loadNotePresets()).toEqual([
      { label: 'A', text: 'first' }, { label: 'B', text: 'b' },
    ])
    let presets: NotePreset[] = []
    for (let i = 0; i < MAX_NOTE_PRESETS + 5; i++) {
      presets = upsertNotePreset(presets, `p${i}`, `t${i}`)
    }
    // In-memory list matches what is persisted: nothing silently vanishes.
    expect(presets).toHaveLength(MAX_NOTE_PRESETS)
    saveNotePresets(presets)
    expect(loadNotePresets()).toHaveLength(MAX_NOTE_PRESETS)
  })
})
