import { render, screen } from '@testing-library/react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { Spinner } from '@/components/ui/spinner'
import { Button } from '@/components/ui/button'
import { LoadingState } from '@/components/ui/loading-state'
import { TabErrorBoundary, TabSkeleton } from '@/App'

function Boom({ chunk = false }: { chunk?: boolean }): never {
  throw new Error(chunk ? 'Failed to fetch dynamically imported module: /assets/SettingsTab-abc123.js' : 'boom')
}

describe('loading primitives', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('Spinner is decorative (hidden from assistive tech) and animated', () => {
    const { container } = render(<Spinner />)
    const svg = container.querySelector('svg')!
    expect(svg).toHaveAttribute('aria-hidden', 'true')
    expect(svg.getAttribute('class')).toContain('animate-spin')
  })

  it('Button shows a spinner, disables itself and swaps in loadingText while loading', () => {
    render(<Button loading loadingText="Saving…">Save</Button>)
    const btn = screen.getByRole('button')
    expect(btn).toBeDisabled()
    expect(btn).toHaveAttribute('aria-busy', 'true')
    expect(btn.querySelector('svg')).not.toBeNull()
    expect(screen.getByText('Saving…')).toBeInTheDocument()
    expect(screen.queryByText('Save')).not.toBeInTheDocument()
  })

  it('Button is a normal button when not loading', () => {
    render(<Button>Go</Button>)
    const btn = screen.getByRole('button', { name: 'Go' })
    expect(btn).toBeEnabled()
    expect(btn).not.toHaveAttribute('aria-busy')
    expect(btn.querySelector('svg')).toBeNull()
  })

  it('LoadingState exposes a live-region status with its label', () => {
    render(<LoadingState label="Loading runs…" />)
    const status = screen.getByRole('status')
    expect(status).toHaveTextContent('Loading runs…')
  })
})

describe('tab crash recovery', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('offers a reload for a stale lazy chunk instead of a futile retry', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    render(<TabErrorBoundary name="Settings"><Boom chunk /></TabErrorBoundary>)
    expect(screen.getByText('This tab failed to load')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reload page' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
  })

  it('keeps the retry for an ordinary render error, with reload as a fallback', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    render(<TabErrorBoundary name="History"><Boom /></TabErrorBoundary>)
    expect(screen.getByText('This tab crashed')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reload page' })).toBeInTheDocument()
  })

  it('TabSkeleton is a busy region shaped per tab', () => {
    const { container } = render(<TabSkeleton variant="hardware" />)
    const region = container.querySelector('[aria-busy="true"]')
    expect(region).not.toBeNull()
    expect(region).toHaveAttribute('aria-label', 'Loading')
  })
})
