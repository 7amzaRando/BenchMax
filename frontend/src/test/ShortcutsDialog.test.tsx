import { useEffect } from 'react'
import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import ShortcutsDialog from '@/components/ShortcutsDialog'
import { BenchMaxProvider, useAppDispatch } from '@/lib/context'

function Harness({ show }: { show: boolean }) {
  const dispatch = useAppDispatch()
  useEffect(() => {
    dispatch({ type: 'SET_SHOW_SHORTCUTS', payload: show })
  }, [dispatch, show])
  return (
    <>
      <button>outside</button>
      <ShortcutsDialog />
    </>
  )
}

describe('ShortcutsDialog', () => {
  it('stays hidden until asked to show', () => {
    render(<BenchMaxProvider><Harness show={false} /></BenchMaxProvider>)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('lists every keyboard shortcut', () => {
    render(<BenchMaxProvider><Harness show /></BenchMaxProvider>)
    expect(screen.getByRole('dialog', { name: 'Keyboard shortcuts' })).toBeInTheDocument()
    for (const label of ['Command palette', 'Switch tabs', 'Start benchmark', 'Halt run', 'Close this dialog', 'Toggle shortcuts helper']) {
      expect(screen.getByText(label)).toBeInTheDocument()
    }
    for (const key of ['Ctrl + K', 'Ctrl + 1..6', 'Ctrl + Enter', 'Ctrl + .', 'Escape', '?']) {
      expect(screen.getByText(key)).toBeInTheDocument()
    }
  })

  it('closes from the close button', () => {
    render(<BenchMaxProvider><Harness show /></BenchMaxProvider>)
    fireEvent.click(screen.getByRole('button', { name: 'Close shortcuts' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('closes on a backdrop click but not on a click inside the panel', () => {
    render(<BenchMaxProvider><Harness show /></BenchMaxProvider>)
    fireEvent.click(screen.getByText('Keyboard Shortcuts'))
    expect(screen.getByRole('dialog', { name: 'Keyboard shortcuts' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('dialog', { name: 'Keyboard shortcuts' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('moves focus into the dialog and restores it on close', () => {
    const view = render(<BenchMaxProvider><Harness show={false} /></BenchMaxProvider>)
    const outside = screen.getByRole('button', { name: 'outside' })
    outside.focus()
    view.rerender(<BenchMaxProvider><Harness show /></BenchMaxProvider>)
    const panel = screen.getByRole('dialog', { name: 'Keyboard shortcuts' }).querySelector('[tabindex="-1"]')
    expect(panel).toHaveFocus()
    fireEvent.click(screen.getByRole('button', { name: 'Close shortcuts' }))
    expect(outside).toHaveFocus()
  })
})
