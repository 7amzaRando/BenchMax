import { useEffect } from 'react'
import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, beforeEach } from 'vitest'
import GettingStarted from '@/components/GettingStarted'
import { BenchMaxProvider, useAppDispatch, useAppSelector } from '@/lib/context'

const DISMISS_KEY = 'benchmax-welcome-dismissed'

function Harness({ initialTab = 'run' }: { initialTab?: string }) {
  const dispatch = useAppDispatch()
  const tab = useAppSelector(s => s.activeTab)
  useEffect(() => {
    dispatch({ type: 'SET_ACTIVE_TAB', payload: initialTab })
  }, [dispatch, initialTab])
  return (
    <>
      <GettingStarted />
      <span data-testid="active-tab">{tab}</span>
    </>
  )
}

describe('GettingStarted', () => {
  beforeEach(() => localStorage.clear())

  it('welcomes first-time users with the three steps', () => {
    render(<BenchMaxProvider><GettingStarted /></BenchMaxProvider>)
    expect(screen.getByRole('dialog', { name: 'Welcome to BenchMax' })).toBeInTheDocument()
    for (const step of ['Connect your model', 'Run a benchmark', 'Compare results']) {
      expect(screen.getByText(step)).toBeInTheDocument()
    }
  })

  it('stays hidden when the welcome was dismissed before', () => {
    localStorage.setItem(DISMISS_KEY, '1')
    render(<BenchMaxProvider><GettingStarted /></BenchMaxProvider>)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('dismisses and remembers the choice', () => {
    render(<BenchMaxProvider><GettingStarted /></BenchMaxProvider>)
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(localStorage.getItem(DISMISS_KEY)).toBe('1')
  })

  it('Go to Connection dismisses and switches to the Connection tab', () => {
    render(<BenchMaxProvider><Harness initialTab="run" /></BenchMaxProvider>)
    expect(screen.getByTestId('active-tab')).toHaveTextContent('run')
    fireEvent.click(screen.getByRole('button', { name: 'Go to Connection' }))
    expect(screen.getByTestId('active-tab')).toHaveTextContent('connection')
    expect(localStorage.getItem(DISMISS_KEY)).toBe('1')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('closes on a backdrop click but not on a click inside the panel', () => {
    render(<BenchMaxProvider><GettingStarted /></BenchMaxProvider>)
    fireEvent.click(screen.getByText('Welcome to BenchMax'))
    expect(screen.getByRole('dialog', { name: 'Welcome to BenchMax' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('dialog', { name: 'Welcome to BenchMax' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(localStorage.getItem(DISMISS_KEY)).toBe('1')
  })
})
