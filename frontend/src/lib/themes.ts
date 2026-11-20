// Theme registry — single source of truth for the theme picker (Settings)
// and the family toggle (TopBar). Persisted under `benchmax-theme`.

export type ThemeId = 'light' | 'dark' | 'obsidian' | 'nord' | 'classic' | 'oak' | 'walnut'
export type ThemeFamily = 'light' | 'dark'

export interface ThemeMeta {
  id: ThemeId
  name: string
  desc: string
  family: ThemeFamily
  /** bg / surface / accent swatches for the picker card */
  swatches: [string, string, string]
}

export const THEMES: ThemeMeta[] = [
  { id: 'light',    name: 'Light',    desc: 'Cool slate, the default light look',        family: 'light', swatches: ['#f8fafc', '#ffffff', '#6366f1'] },
  { id: 'dark',     name: 'Dark',     desc: 'Deep navy, the default dark look',          family: 'dark',  swatches: ['#0b0f1e', '#121a2e', '#818cf8'] },
  { id: 'obsidian', name: 'Obsidian', desc: 'True-black volcanic glass, ember accent',   family: 'dark',  swatches: ['#050507', '#101016', '#f97316'] },
  { id: 'nord',     name: 'Nord',     desc: 'Polar night with frost accents',            family: 'dark',  swatches: ['#2e3440', '#3b4252', '#88c0d0'] },
  { id: 'classic',  name: 'Classic',  desc: 'Win-style gray desktop, steel accents',     family: 'light', swatches: ['#c9c6bf', '#eceae4', '#3a6ea5'] },
  { id: 'oak',      name: 'Oak',      desc: 'Light warm wood, saddle-brown accent',      family: 'light', swatches: ['#f1e6d0', '#fbf5e8', '#8b5a2b'] },
  { id: 'walnut',   name: 'Walnut',   desc: 'Dark walnut with brass and cream',          family: 'dark',  swatches: ['#17110a', '#231a11', '#d4a05a'] },
]

export const THEME_MAP: Record<ThemeId, ThemeMeta> = Object.fromEntries(
  THEMES.map(t => [t.id, t]),
) as Record<ThemeId, ThemeMeta>

export const DEFAULT_LIGHT: ThemeId = 'light'
export const DEFAULT_DARK: ThemeId = 'dark'

export const THEME_STORAGE_KEY = 'benchmax-theme'
export const LAST_LIGHT_KEY = 'benchmax-theme-last-light'
export const LAST_DARK_KEY = 'benchmax-theme-last-dark'

export function isThemeId(value: unknown): value is ThemeId {
  return typeof value === 'string' && value in THEME_MAP
}

export function themeFamily(id: ThemeId): ThemeFamily {
  return THEME_MAP[id].family
}

export function isDarkTheme(id: ThemeId): boolean {
  return themeFamily(id) === 'dark'
}
