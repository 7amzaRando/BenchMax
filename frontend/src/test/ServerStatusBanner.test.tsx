import { useEffect } from 'react'
import { render, screen } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import ServerStatusBanner from '@/components/ServerStatusBanner'
import { BenchMaxProvider, useAppDispatch } from '@/lib/context'

function Harness({ online }: { online: boolean }) {
  const dispatch = useAppDispatch()
  useEffect(() => {
    dispatch({ type: 'SET_SERVER_ONLINE', payload: online })
  }, [dispatch, online])
  return <ServerStatusBanner />
}

describe('ServerStatusBanner', () => {
  it('renders nothing while the server is reachable', () => {
    render(<BenchMaxProvider><Harness online /></BenchMaxProvider>)
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })

  it('announces an unreachable server politely', () => {
    render(<BenchMaxProvider><Harness online={false} /></BenchMaxProvider>)
    const banner = screen.getByRole('status')
    expect(banner).toHaveAttribute('aria-live', 'polite')
    expect(banner).toHaveTextContent('Server unreachable — reconnecting…')
  })

  it('disappears once the server is back online', () => {
    const view = render(<BenchMaxProvider><Harness online={false} /></BenchMaxProvider>)
    expect(screen.getByRole('status')).toBeInTheDocument()
    view.rerender(<BenchMaxProvider><Harness online /></BenchMaxProvider>)
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })
})
