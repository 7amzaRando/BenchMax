import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import pkg from '../../package.json'
import {
  THEMES, THEME_MAP, isThemeId, isDarkTheme, themeFamily,
  DEFAULT_LIGHT, DEFAULT_DARK,
} from '@/lib/themes'
import { APP_VERSION, BENCHMARK_COUNT } from '@/lib/version'

describe('themes registry', () => {
  it('has 7 themes with unique ids', () => {
    expect(THEMES).toHaveLength(7)
    expect(new Set(THEMES.map(t => t.id)).size).toBe(7)
  })

  it('every registry entry has a swatch triple and a family', () => {
    for (const t of THEMES) {
      expect(t.swatches).toHaveLength(3)
      expect(['light', 'dark']).toContain(t.family)
      expect(t.name).toBeTruthy()
    }
  })

  it('THEME_MAP keys match THEMES ids', () => {
    expect(Object.keys(THEME_MAP).sort()).toEqual(THEMES.map(t => t.id).sort())
  })

  it('isThemeId accepts known ids, rejects garbage', () => {
    for (const t of THEMES) expect(isThemeId(t.id)).toBe(true)
    expect(isThemeId('solarized')).toBe(false)
    expect(isThemeId('')).toBe(false)
    expect(isThemeId(null)).toBe(false)
    expect(isThemeId(undefined)).toBe(false)
    expect(isThemeId(42)).toBe(false)
  })

  it('isDarkTheme families are consistent with family()', () => {
    expect(isDarkTheme('light')).toBe(false)
    expect(isDarkTheme('dark')).toBe(true)
    expect(isDarkTheme('obsidian')).toBe(true)
    expect(isDarkTheme('nord')).toBe(true)
    expect(isDarkTheme('classic')).toBe(false)
    expect(isDarkTheme('oak')).toBe(false)
    expect(isDarkTheme('walnut')).toBe(true)
    for (const t of THEMES) expect(isDarkTheme(t.id)).toBe(t.family === 'dark')
  })

  it('DEFAULT_LIGHT and DEFAULT_DARK exist and have opposite families', () => {
    expect(themeFamily(DEFAULT_LIGHT)).toBe('light')
    expect(themeFamily(DEFAULT_DARK)).toBe('dark')
  })
})

describe('version constants', () => {
  it('APP_VERSION matches package.json', () => {
    expect(APP_VERSION).toBe(pkg.version)
  })

  it('BENCHMARK_COUNT matches the live backend catalog size', () => {
    // Derive from the server config (the API's source of truth) instead of
    // duplicating a magic number in the test.
    const configPath = join(process.cwd(), '..', 'backend', 'config.py')
    const source = readFileSync(configPath, 'utf8')
    const block = /^BENCHMARKS = \[([\s\S]*?)^\]/m.exec(source)?.[1] ?? ''
    const catalogSize = [...block.matchAll(/^    \(/gm)].length
    expect(catalogSize).toBeGreaterThan(0)
    expect(BENCHMARK_COUNT).toBe(catalogSize)
  })
})
