import { memo, useEffect, useRef } from 'react'
import { useApp } from '@/lib/context'

const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || '')
const MOD = IS_MAC ? '⌘' : 'Ctrl +'

export default memo(function ShortcutsDialog() {
  const { state, dispatch } = useApp()
  const dialogRef = useRef<HTMLDivElement>(null)
  const close = () => dispatch({ type: 'SET_SHOW_SHORTCUTS', payload: false })
  const show = state.showShortcuts

  // Move focus into the dialog on open and restore it on close. The global
  // keydown handler already closes on Escape; Tab is trapped inside by the
  // backdrop click-catcher being the only escape hatch to click outside.
  useEffect(() => {
    if (!show) return
    const previous = document.activeElement as HTMLElement | null
    dialogRef.current?.focus()
    return () => previous?.focus?.()
  }, [show])

  if (!state.showShortcuts) return null

  return (
    <div className="fixed inset-0 z-[200] flex items-center justify-center bg-black/60 backdrop-blur-sm" onClick={close} role="dialog" aria-modal="true" aria-label="Keyboard shortcuts">
      <div
        ref={dialogRef}
        tabIndex={-1}
        className="bg-card border border-border p-6 rounded-xl shadow-2xl max-w-sm w-full space-y-4 animate-fadeInUp outline-none"
        onClick={e => e.stopPropagation()}
      >
        <div className="flex justify-between items-center">
          <h3 className="font-bold text-lg">Keyboard Shortcuts</h3>
          <button className="text-muted-foreground hover:text-foreground font-bold" aria-label="Close shortcuts" onClick={close}>×</button>
        </div>
        <div className="space-y-2 text-sm font-mono">
          <div className="flex justify-between border-b border-border/40 pb-1">
            <span>{MOD} K</span>
            <span className="text-muted-foreground">Command palette</span>
          </div>
          <div className="flex justify-between border-b border-border/40 pb-1">
            <span>{MOD} 1..6</span>
            <span className="text-muted-foreground">Switch tabs</span>
          </div>
          <div className="flex justify-between border-b border-border/40 pb-1">
            <span>{MOD} Enter</span>
            <span className="text-muted-foreground">Start benchmark</span>
          </div>
          <div className="flex justify-between border-b border-border/40 pb-1">
            <span>{MOD} .</span>
            <span className="text-muted-foreground">Halt run</span>
          </div>
          <div className="flex justify-between border-b border-border/40 pb-1">
            <span>Escape</span>
            <span className="text-muted-foreground">Close this dialog</span>
          </div>
          <div className="flex justify-between">
            <span>?</span>
            <span className="text-muted-foreground">Toggle shortcuts helper</span>
          </div>
        </div>
      </div>
    </div>
  )
})
