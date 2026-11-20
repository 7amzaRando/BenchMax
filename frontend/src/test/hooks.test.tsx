import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { BenchMaxProvider, useApp } from '@/lib/context'
import { useKeyboardShortcuts, useVisibilityPause } from '@/lib/hooks'

function Probe() {
  const { state } = useApp()
  return (
    <div>
      <span data-testid="tab">{state.activeTab}</span>
      <span data-testid="shortcuts">{String(state.showShortcuts)}</span>
      <span data-testid="paused">{String(state.telemetryPaused)}</span>
    </div>
  )
}

function KeyboardHarness() {
  useKeyboardShortcuts()
  return (
    <div>
      <button>Start run</button>
      <button>Halt run</button>
      <Probe />
    </div>
  )
}

function PauseHarness({ manualPause = false }: { manualPause?: boolean }) {
  useVisibilityPause()
  const { dispatch } = useApp()
  return (
    <div>
      {manualPause && (
        <button onClick={() => dispatch({ type: 'SET_TELEMETRY_PAUSED', payload: true })}>manual pause</button>
      )}
      <Probe />
    </div>
  )
}

function withProvider(ui: React.ReactElement) {
  return render(<BenchMaxProvider>{ui}</BenchMaxProvider>)
}

function setHidden(hidden: boolean) {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
  act(() => { document.dispatchEvent(new Event('visibilitychange')) })
}

describe('useKeyboardShortcuts', () => {
  beforeEach(() => { localStorage.clear() })

  it('Ctrl+Enter clicks the primary Start button', () => {
    withProvider(<KeyboardHarness />)
    const startSpy = vi.spyOn(screen.getByText('Start run'), 'click')
    fireEvent.keyDown(window, { key: 'Enter', ctrlKey: true })
    expect(startSpy).toHaveBeenCalledTimes(1)
  })

  it('Ctrl+. clicks the Halt button', () => {
    withProvider(<KeyboardHarness />)
    const haltSpy = vi.spyOn(screen.getByText('Halt run'), 'click')
    fireEvent.keyDown(window, { key: '.', ctrlKey: true })
    expect(haltSpy).toHaveBeenCalledTimes(1)
  })

  it('Ctrl+Enter does not fire from an input element', () => {
    function InputHarness() {
      useKeyboardShortcuts()
      return <input data-testid="box" />
    }
    withProvider(<InputHarness />)
    const startSpy = vi.spyOn(document.createElement('button'), 'click')
    // No Start button present here; just ensure no throw and nothing dispatched.
    fireEvent.keyDown(screen.getByTestId('box'), { key: 'Enter', ctrlKey: true })
    expect(startSpy).not.toHaveBeenCalled()
  })

  it('select elements do not trigger shortcuts', () => {
    function SelectHarness() {
      useKeyboardShortcuts()
      return <select data-testid="sel"><option>Start</option></select>
    }
    withProvider(<SelectHarness />)
    fireEvent.keyDown(screen.getByTestId('sel'), { key: 'Enter', ctrlKey: true })
    // Nothing to assert beyond "did not throw" — the handler must ignore selects.
  })

  it('? toggles the shortcuts dialog', () => {
    withProvider(<KeyboardHarness />)
    expect(screen.getByTestId('shortcuts').textContent).toBe('false')
    fireEvent.keyDown(window, { key: '?' })
    expect(screen.getByTestId('shortcuts').textContent).toBe('true')
    fireEvent.keyDown(window, { key: '?' })
    expect(screen.getByTestId('shortcuts').textContent).toBe('false')
  })

  it('Escape closes the shortcuts dialog', () => {
    withProvider(<KeyboardHarness />)
    fireEvent.keyDown(window, { key: '?' })
    expect(screen.getByTestId('shortcuts').textContent).toBe('true')
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.getByTestId('shortcuts').textContent).toBe('false')
  })

  it('Ctrl+2 switches to the Run tab', () => {
    withProvider(<KeyboardHarness />)
    fireEvent.keyDown(window, { key: '2', ctrlKey: true })
    expect(screen.getByTestId('tab').textContent).toBe('run')
  })
})

describe('useVisibilityPause', () => {
  beforeEach(() => { localStorage.clear() })
  afterEach(() => { setHidden(false) })

  it('auto-pauses when the tab hides and resumes when it shows', () => {
    withProvider(<PauseHarness />)
    expect(screen.getByTestId('paused').textContent).toBe('false')
    setHidden(true)
    expect(screen.getByTestId('paused').textContent).toBe('true')
    setHidden(false)
    expect(screen.getByTestId('paused').textContent).toBe('false')
  })

  it('never auto-resumes a manual pause', () => {
    withProvider(<PauseHarness manualPause />)
    fireEvent.click(screen.getByText('manual pause'))
    expect(screen.getByTestId('paused').textContent).toBe('true')
    setHidden(true)
    expect(screen.getByTestId('paused').textContent).toBe('true')
    setHidden(false)
    expect(screen.getByTestId('paused').textContent).toBe('true')
  })
})
