import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { useAppDispatch } from '@/lib/context'
import { useDialogFocusTrap } from '@/lib/hooks'
import { THEMES, type ThemeId } from '@/lib/themes'

interface PaletteAction {
  id: string
  label: string
  section: 'Navigate' | 'Appearance' | 'Actions'
  keywords: string
  hint?: string
  run: () => void
}

// Match the labels advertised by the shortcuts dialog / sidebar on both platforms.
const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || '')
const MOD = IS_MAC ? '⌘' : 'Ctrl +'

const TABS: Array<{ id: string; label: string; hint: string }> = [
  { id: 'connection', label: 'Go to Connection', hint: `${MOD} 1` },
  { id: 'run', label: 'Go to Run', hint: `${MOD} 2` },
  { id: 'hardware', label: 'Go to Hardware', hint: `${MOD} 3` },
  { id: 'history', label: 'Go to History', hint: `${MOD} 4` },
  { id: 'leaderboard', label: 'Go to Leaderboard', hint: `${MOD} 5` },
  { id: 'settings', label: 'Go to Settings', hint: `${MOD} 6` },
]

// Same pattern as the global Start/Halt shortcuts in hooks.ts - find the
// visible button by its label instead of reaching into page state.
function findActionButton(pattern: RegExp): HTMLButtonElement | undefined {
  return Array.from(document.querySelectorAll('button')).find(b =>
    !b.disabled && pattern.test((b.textContent || '').trim()))
}

export default memo(function CommandPalette() {
  const dispatch = useAppDispatch()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const dialogRef = useRef<HTMLDivElement>(null)

  const actions = useMemo<PaletteAction[]>(() => {
    const tabActions: PaletteAction[] = TABS.map(t => ({
      id: `tab-${t.id}`,
      label: t.label,
      section: 'Navigate',
      keywords: `${t.id} tab page view`,
      hint: t.hint,
      run: () => dispatch({ type: 'SET_ACTIVE_TAB', payload: t.id }),
    }))
    const themeActions: PaletteAction[] = THEMES.map(t => ({
      id: `theme-${t.id}`,
      label: `Theme: ${t.name}`,
      section: 'Appearance',
      keywords: `${t.id} ${t.name} ${t.desc} theme dark light`,
      run: () => dispatch({ type: 'SET_THEME', payload: t.id as ThemeId }),
    }))
    const misc: PaletteAction[] = [
      {
        id: 'start-run',
        label: 'Start benchmark',
        section: 'Actions',
        keywords: 'start run benchmark begin go',
        hint: `${MOD} Enter`,
        run: () => findActionButton(/^Start/)?.click(),
      },
      {
        id: 'halt-run',
        label: 'Halt run',
        section: 'Actions',
        keywords: 'halt stop cancel abort run',
        hint: `${MOD} .`,
        run: () => findActionButton(/^(Halt|Stop)/)?.click(),
      },
      {
        id: 'shortcuts',
        label: 'Show keyboard shortcuts',
        section: 'Actions',
        keywords: 'shortcuts keys keyboard help ?',
        hint: '?',
        run: () => dispatch({ type: 'SET_SHOW_SHORTCUTS', payload: true }),
      },
    ]
    return [...tabActions, ...themeActions, ...misc]
  }, [dispatch])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return actions
    const terms = q.split(/\s+/).filter(Boolean)
    return actions.filter(a => {
      const hay = `${a.label} ${a.keywords}`.toLowerCase()
      return terms.every(t => hay.includes(t))
    })
  }, [actions, query])

  // Global open shortcut (Ctrl/Cmd+K or Ctrl/Cmd+P). The palette owns the
  // keydown while open so the global shortcut handler never sees Ctrl+K.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const key = (e.key || '').toLowerCase()
      if (key === 'k' && (e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey) {
        e.preventDefault()
        e.stopPropagation()
        setOpen(v => !v)
        return
      }
      if (key === 'p' && (e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey) {
        e.preventDefault()
        e.stopPropagation()
        setOpen(v => !v)
        return
      }
      if (!open) return
      // Navigation keys are handled here (capture phase) so they win over the
      // global shortcut handler while the palette is open.
      if (key === 'escape') { e.preventDefault(); setOpen(false); return }
      if (key === 'arrowdown') { e.preventDefault(); setSelected(s => Math.min(s + 1, filtered.length - 1)); return }
      if (key === 'arrowup') { e.preventDefault(); setSelected(s => Math.max(s - 1, 0)); return }
      if (key === 'enter') {
        e.preventDefault()
        const action = filtered[selected]
        if (action) { setOpen(false); action.run() }
        return
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [open, filtered, selected])

  // Reset search state per opening; focus/tab trapping is handled by the trap.
  useEffect(() => {
    if (!open) return
    setQuery('')
    setSelected(0)
  }, [open])

  useDialogFocusTrap(dialogRef, open)

  // The trap focuses the dialog container first; the palette then autofocuses
  // its input so typing works immediately.
  useEffect(() => {
    if (!open) return
    const t = window.setTimeout(() => inputRef.current?.focus(), 0)
    return () => window.clearTimeout(t)
  }, [open])

  // Keep the selection inside the filtered range and scrolled into view.
  useEffect(() => { setSelected(s => Math.min(s, Math.max(0, filtered.length - 1))) }, [filtered.length])
  useEffect(() => {
    const el = listRef.current?.querySelector<HTMLElement>(`[role="option"][data-index="${selected}"]`)
    el?.scrollIntoView({ block: 'nearest' })
  }, [selected])

  if (!open) return null

  let lastSection = ''
  return (
    <div className="fixed inset-0 z-[210] flex justify-center pt-[15vh] bg-black/50 backdrop-blur-sm" onClick={() => setOpen(false)} role="dialog" aria-modal="true" aria-label="Command palette">
      <div ref={dialogRef} className="w-full max-w-lg h-fit bg-card border border-border rounded-xl shadow-2xl overflow-hidden animate-fadeInUp outline-none" onClick={e => e.stopPropagation()}>
        <input
          ref={inputRef}
          value={query}
          onChange={e => { setQuery(e.target.value); setSelected(0) }}
          placeholder="Type a command or search…"
          aria-label="Command"
          aria-expanded="true"
          aria-controls="command-palette-list"
          aria-activedescendant={filtered[selected] ? `cmd-${filtered[selected].id}` : undefined}
          className="w-full px-4 py-3 bg-transparent border-b border-border text-sm outline-none placeholder:text-muted-foreground"
        />
        <div ref={listRef} id="command-palette-list" role="listbox" aria-label="Commands" className="max-h-80 overflow-y-auto py-1">
          {filtered.length === 0 && (
            <div className="px-4 py-6 text-center text-xs text-muted-foreground">No commands match &ldquo;{query}&rdquo;</div>
          )}
          {filtered.map((action, i) => {
            const header = action.section !== lastSection ? action.section : null
            lastSection = action.section
            return (
              <div key={action.id}>
                {header && <div className="px-4 pt-2 pb-1 text-[10px] uppercase tracking-wider text-muted-foreground">{header}</div>}
                <button
                  id={`cmd-${action.id}`}
                  role="option"
                  aria-selected={i === selected}
                  data-index={i}
                  className={`w-full flex items-center gap-3 px-4 py-2 text-left text-xs ${i === selected ? 'bg-[var(--primary-soft)] text-primary' : 'text-foreground'}`}
                  onMouseEnter={() => setSelected(i)}
                  onClick={() => { setOpen(false); action.run() }}
                >
                  <span className="flex-1 truncate">{action.label}</span>
                  {action.hint && <kbd className="px-1.5 py-0.5 rounded border bg-muted font-mono text-[10px] leading-none text-muted-foreground">{action.hint}</kbd>}
                </button>
              </div>
            )
          })}
        </div>
        <div className="px-4 py-2 border-t border-border flex items-center gap-3 text-[10px] text-muted-foreground">
          <span><kbd className="px-1.5 py-0.5 rounded border bg-muted font-mono leading-none">↑↓</kbd> navigate</span>
          <span><kbd className="px-1.5 py-0.5 rounded border bg-muted font-mono leading-none">Enter</kbd> run</span>
          <span><kbd className="px-1.5 py-0.5 rounded border bg-muted font-mono leading-none">Esc</kbd> close</span>
          <span className="ml-auto opacity-70">{MOD} K</span>
        </div>
      </div>
    </div>
  )
})
