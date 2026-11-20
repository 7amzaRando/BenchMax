import { describe, it, expect } from 'vitest'
// vite/client types `*?raw` as string; keeps this test free of node fs/path deps.
// eslint-disable-next-line import/no-unresolved
import css from '../index.css?raw'

interface ThemeTokens { [k: string]: string }

function parseThemes(source: string): Map<string, ThemeTokens> {
  const themes = new Map<string, ThemeTokens>()
  const blockRe = /([^{}]+)\{([^{}]+)\}/g
  let m: RegExpExecArray | null
  while ((m = blockRe.exec(source)) !== null) {
    const selector = m[1]
    const body = m[2]
    const tokenRe = /--([a-z0-9-]+):\s*([^;]+);/g
    const tokens: ThemeTokens = {}
    let t: RegExpExecArray | null
    while ((t = tokenRe.exec(body)) !== null) tokens[`--${t[1]}`] = t[2].trim()
    const names: string[] = []
    for (const part of selector.split(',')) {
      const s = part.trim()
      const dataTheme = s.match(/\[data-theme="([^"]+)"\]/)
      if (dataTheme) names.push(dataTheme[1])
      else if (s === '.dark') names.push('dark')
      else if (s === ':root') names.push('light')
    }
    for (const name of names) {
      if (Object.keys(tokens).length === 0) continue
      themes.set(name, { ...(themes.get(name) ?? {}), ...tokens })
    }
  }
  return themes
}

function parseColor(c: string): [number, number, number] | null {
  const hex = c.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i)
  if (hex) {
    let h = hex[1]
    if (h.length === 3) h = h.split('').map(ch => ch + ch).join('')
    const n = parseInt(h, 16)
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
  }
  const rgb = c.match(/^rgba?\(\s*(\d+(?:\.\d+)?)[, ]\s*(\d+(?:\.\d+)?)[, ]\s*(\d+(?:\.\d+)?)/)
  if (rgb) return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])]
  return null
}

function luminance([r, g, b]: [number, number, number]): number {
  const lin = (v: number) => {
    const s = v / 255
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4)
  }
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
}

function contrast(a: string, b: string): number | null {
  const ca = parseColor(a)
  const cb = parseColor(b)
  if (!ca || !cb) return null
  const la = luminance(ca)
  const lb = luminance(cb)
  const [lighter, darker] = la >= lb ? [la, lb] : [lb, la]
  return (lighter + 0.05) / (darker + 0.05)
}

const themes = parseThemes(css)
const EXPECTED = ['light', 'dark', 'obsidian', 'nord', 'classic', 'oak', 'walnut']

describe('theme contrast (WCAG AA)', () => {
  for (const name of EXPECTED) {
    it(`${name}: tokens present and AA-legible`, () => {
      const t = themes.get(name)
      expect(t, `theme "${name}" not found in index.css`).toBeTruthy()
      const required = ['--background', '--card-bg', '--foreground', '--muted-fg', '--border-color', '--primary']
      for (const key of required) expect(t![key], `${name} missing ${key}`).toBeTruthy()

      const fgBg = contrast(t!['--foreground'], t!['--background'])!
      const fgCard = contrast(t!['--foreground'], t!['--card-bg'])!
      const mutedBg = contrast(t!['--muted-fg'], t!['--background'])!
      const mutedCard = contrast(t!['--muted-fg'], t!['--card-bg'])!
      const primaryBg = contrast(t!['--primary'], t!['--background'])!

      // AA: 4.5:1 for normal text; 3:1 for large text / UI accents
      expect(fgBg, `${name} foreground on background`).toBeGreaterThanOrEqual(4.5)
      expect(fgCard, `${name} foreground on card`).toBeGreaterThanOrEqual(4.5)
      expect(mutedBg, `${name} muted-fg on background`).toBeGreaterThanOrEqual(4.5)
      expect(mutedCard, `${name} muted-fg on card`).toBeGreaterThanOrEqual(4.5)
      expect(primaryBg, `${name} primary on background`).toBeGreaterThanOrEqual(3)
    })
  }

  it('every theme has the same token contract', () => {
    const keys = new Set<string>()
    for (const t of themes.values()) for (const k of Object.keys(t)) keys.add(k)
    for (const name of EXPECTED) {
      const t = themes.get(name)!
      for (const key of ['--background', '--card-bg', '--foreground', '--muted-bg', '--muted-fg', '--border-color', '--primary', '--ring', '--chart-grid']) {
        expect(t[key], `${name} missing ${key}`).toBeTruthy()
      }
    }
  })
})
