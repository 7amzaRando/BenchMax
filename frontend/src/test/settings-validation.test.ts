import { describe, it, expect, beforeEach } from 'vitest'
import { sanitizeSettingsPatch, sanitizeSettings, DEFAULT_SETTINGS } from '@/lib/context'

describe('sanitizeSettingsPatch', () => {
  it('drops unknown keys', () => {
    const patch = sanitizeSettingsPatch({ runPollMs: 5000, evilInjection: true })
    expect(patch.runPollMs).toBe(5000)
    expect('evilInjection' in patch).toBe(false)
  })

  it('clamps out-of-range numbers', () => {
    const patch = sanitizeSettingsPatch({ runPollMs: 1, healthPollMs: 999999, hardwarePollMs: 10 })
    expect(patch.runPollMs).toBe(500)
    expect(patch.healthPollMs).toBe(120000)
    expect(patch.hardwarePollMs).toBe(1000)
  })

  it('accepts numeric strings but rejects NaN/garbage', () => {
    expect(sanitizeSettingsPatch({ runPollMs: '2000' }).runPollMs).toBe(2000)
    expect(sanitizeSettingsPatch({ runPollMs: 'abc' }).runPollMs).toBeUndefined()
    expect(sanitizeSettingsPatch({ runPollMs: NaN }).runPollMs).toBeUndefined()
    expect(sanitizeSettingsPatch({ runPollMs: null }).runPollMs).toBeUndefined()
  })

  it('filters exportFormat to the allowed enum', () => {
    expect(sanitizeSettingsPatch({ exportFormat: 'XLSX' }).exportFormat).toBe('XLSX')
    expect(sanitizeSettingsPatch({ exportFormat: 'PDF' }).exportFormat).toBeUndefined()
    expect(sanitizeSettingsPatch({ exportFormat: 'csv' }).exportFormat).toBeUndefined()
  })

  it('validates providerUrl is http(s) or empty', () => {
    expect(sanitizeSettingsPatch({ providerUrl: 'http://localhost:1234/v1' }).providerUrl).toBe('http://localhost:1234/v1')
    expect(sanitizeSettingsPatch({ providerUrl: 'https://api.example.com/v1' }).providerUrl).toBe('https://api.example.com/v1')
    expect(sanitizeSettingsPatch({ providerUrl: 'javascript:alert(1)' }).providerUrl).toBeUndefined()
    expect(sanitizeSettingsPatch({ providerUrl: 'not a url' }).providerUrl).toBeUndefined()
  })

  it('type-checks booleans', () => {
    expect(sanitizeSettingsPatch({ notifyOnRunComplete: true }).notifyOnRunComplete).toBe(true)
    expect(sanitizeSettingsPatch({ notifyOnRunComplete: 'yes' }).notifyOnRunComplete).toBeUndefined()
  })

  it('clamps runDefaults ranges', () => {
    const patch = sanitizeSettingsPatch({
      runDefaults: { temperature: 99, maxTokens: -5, streamRetries: 42, contextLength: 10 ** 9 },
    })
    expect(patch.runDefaults?.temperature).toBe(2)
    expect(patch.runDefaults?.maxTokens).toBe(1)
    expect(patch.runDefaults?.streamRetries).toBe(5)
    expect(patch.runDefaults?.contextLength).toBe(1048576)
  })

  it('rejects runDefaults that is not an object', () => {
    expect(sanitizeSettingsPatch({ runDefaults: 'nope' }).runDefaults).toBeUndefined()
  })

  it('caps systemPrompt length', () => {
    const patch = sanitizeSettingsPatch({ runDefaults: { systemPrompt: 'x'.repeat(10000) } })
    expect(patch.runDefaults?.systemPrompt).toHaveLength(5000)
  })

  it('returns empty patch for non-object input', () => {
    expect(sanitizeSettingsPatch(null)).toEqual({})
    expect(sanitizeSettingsPatch('nope')).toEqual({})
    expect(sanitizeSettingsPatch(42)).toEqual({})
  })
})

describe('sanitizeSettings', () => {
  it('fills defaults for missing keys', () => {
    const s = sanitizeSettings({})
    expect(s).toEqual(DEFAULT_SETTINGS)
  })

  it('keeps valid overrides, defaults the rest', () => {
    const s = sanitizeSettings({ runPollMs: 5000, exportFormat: 'JSON' })
    expect(s.runPollMs).toBe(5000)
    expect(s.exportFormat).toBe('JSON')
    expect(s.healthPollMs).toBe(DEFAULT_SETTINGS.healthPollMs)
    expect(s.runDefaults.temperature).toBe(DEFAULT_SETTINGS.runDefaults.temperature)
  })

  it('never returns NaN temperatures', () => {
    const s = sanitizeSettings({ runDefaults: { temperature: 'not-a-number' } })
    expect(Number.isFinite(s.runDefaults.temperature)).toBe(true)
    expect(s.runDefaults.temperature).toBe(DEFAULT_SETTINGS.runDefaults.temperature)
  })
})
