import { describe, it, expect, beforeEach } from 'vitest'
import css from '../index.css?raw'
import { render, screen, act } from '@testing-library/react'
import { THEMES, THEME_STORAGE_KEY } from '@/lib/themes'
import { BenchMaxProvider, useApp } from '@/lib/context'
import { useThemeSync } from '@/lib/hooks'
import { useEffect } from 'react'

// Lightweight structural pin for the 7 themes: every registry theme must have
// a matching CSS block in index.css defining the core design tokens, and
// useThemeSync must stamp <html> with data-theme (+ the `dark` class for
// dark-family themes). This is not a pixel-level snapshot — it fails when a
// theme block is deleted, renamed, or gutted, which is the realistic regression.
const REQUIRED_VARS = ['--primary', '--background', '--foreground', '--card-bg', '--border-color']

function themeBlock(id: string): string | null {
  // 'dark' is the bare `.dark { ... }` base block; 'light' shares `:root, [data-theme="light"]`.
  // Others are `[data-theme="id"] { ... }` or `.dark[data-theme="id"] { ... }`.
  if (id === 'dark') {
    const m = /\.dark\s*\{([^}]*)\}/.exec(css)
    return m ? m[1] : null
  }
  const re = new RegExp(`(?:\\.dark)?\\[data-theme="${id}"\\]\\s*\\{([^}]*)\\}`, 'g')
  const blocks = [...css.matchAll(re)].map(m => m[1])
  return blocks.length ? blocks.join('\n') : null
}

describe('theme CSS coverage (index.css)', () => {
  for (const t of THEMES) {
    it(`theme "${t.id}" has a CSS block defining the core tokens`, () => {
      const block = themeBlock(t.id)
      expect(block, `missing [data-theme="${t.id}"] block in index.css`).not.toBeNull()
      for (const v of REQUIRED_VARS) {
        expect(block).toContain(v)
      }
    })
  }

  it('light/dark base tokens live on :root / .dark selectors', () => {
    expect(css).toMatch(/:root[\s,]*\[data-theme="light"\]\s*\{[^}]*--primary/)
    expect(css).toMatch(/\.dark\s*\{[^}]*--primary/)
  })
})

function ThemeSwitcher({ target }: { target: string }) {
  const { dispatch } = useApp()
  useThemeSync()
  useEffect(() => {
    dispatch({ type: 'SET_THEME', payload: target as never })
  }, [dispatch, target])
  return <span data-testid="ok">ok</span>
}

describe('useThemeSync stamps <html> per theme', () => {
  beforeEach(() => {
    localStorage.clear()
    document.documentElement.removeAttribute('data-theme')
    document.documentElement.classList.remove('dark')
  })

  for (const t of THEMES) {
    it(`applies data-theme="${t.id}" and dark-class=${t.family === 'dark'}`, () => {
      render(<BenchMaxProvider><ThemeSwitcher target={t.id} /></BenchMaxProvider>)
      expect(screen.getByTestId('ok')).toBeInTheDocument()
      expect(document.documentElement.dataset.theme).toBe(t.id)
      expect(document.documentElement.classList.contains('dark')).toBe(t.family === 'dark')
      expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe(t.id)
    })
  }
})
