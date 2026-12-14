import { useEffect } from 'react'
import { render, screen, fireEvent, within } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import Sidebar from '@/components/Sidebar'
import { BenchMaxProvider, useAppDispatch, type Action } from '@/lib/context'

function Setup({ actions }: { actions: Action[] }) {
  const dispatch = useAppDispatch()
  useEffect(() => {
    for (const action of actions) dispatch(action)
  }, [dispatch, actions])
  return null
}

function renderSidebar({ open = false, actions = [], onClose = vi.fn() }: {
  open?: boolean
  actions?: Action[]
  onClose?: () => void
} = {}) {
  render(
    <BenchMaxProvider>
      <Setup actions={actions} />
      <Sidebar open={open} onClose={onClose} />
    </BenchMaxProvider>,
  )
  return { onClose }
}

const SECTIONS = ['Connection', 'Run', 'Hardware', 'History', 'Leaderboard', 'Settings']

describe('Sidebar', () => {
  it('renders all six sections on the desktop rail', () => {
    renderSidebar()
    const rail = screen.getByRole('complementary', { name: 'Primary' })
    for (const label of SECTIONS) {
      expect(within(rail).getByRole('button', { name: label })).toBeInTheDocument()
    }
    expect(within(rail).getByRole('button', { name: 'Run' })).toHaveAttribute('title', 'Run · Ctrl+2')
  })

  it('marks the active section and switches tabs from the rail', () => {
    renderSidebar()
    const rail = screen.getByRole('complementary', { name: 'Primary' })
    expect(within(rail).getByRole('button', { name: 'Connection' })).toHaveAttribute('aria-current', 'page')
    fireEvent.click(within(rail).getByRole('button', { name: 'Leaderboard' }))
    expect(within(rail).getByRole('button', { name: 'Leaderboard' })).toHaveAttribute('aria-current', 'page')
    expect(within(rail).getByRole('button', { name: 'Connection' })).not.toHaveAttribute('aria-current')
  })

  it('opens no mobile drawer until asked', () => {
    renderSidebar({ open: false })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('drawer navigation switches the tab and closes the drawer', () => {
    const onClose = vi.fn()
    renderSidebar({ open: true, onClose })
    const drawer = screen.getByRole('dialog', { name: 'Navigation' })
    expect(within(drawer).getByText('BenchMax')).toBeInTheDocument()
    fireEvent.click(within(drawer).getByRole('button', { name: /^Run/ }))
    expect(onClose).toHaveBeenCalledTimes(1)
    const rail = screen.getByRole('complementary', { name: 'Primary' })
    expect(within(rail).getByRole('button', { name: 'Run' })).toHaveAttribute('aria-current', 'page')
  })

  it('closes the drawer from its close button', () => {
    const onClose = vi.fn()
    renderSidebar({ open: true, onClose })
    fireEvent.click(screen.getByRole('button', { name: 'Close navigation' }))
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('summarises a disconnected provider', () => {
    renderSidebar({ open: true })
    expect(screen.getByText('Not connected')).toBeInTheDocument()
    expect(screen.getByText('Select a provider to begin')).toBeInTheDocument()
  })

  it('summarises the connected model and available models', () => {
    renderSidebar({
      open: true,
      actions: [{
        type: 'SET_CONNECTION',
        payload: { connected: true, selectedModel: 'qwen2.5-7b', models: ['a', 'b', 'c'] },
      }],
    })
    expect(screen.getByText('Connected')).toBeInTheDocument()
    expect(screen.getByText('qwen2.5-7b')).toBeInTheDocument()
    expect(screen.getByText('3 models available')).toBeInTheDocument()
  })

  it('shows a RUN badge while a run is active', () => {
    renderSidebar({ open: true, actions: [{ type: 'SET_ACTIVE_RUN_ID', payload: 12 }] })
    expect(screen.getByText('RUN')).toBeInTheDocument()
  })

  it('links to the project and docs in both layouts', () => {
    renderSidebar({ open: true })
    expect(screen.getByRole('link', { name: 'GitHub' })).toHaveAttribute('href', 'https://github.com/7amzaRando/BenchMax')
    expect(screen.getByRole('link', { name: 'Docs' })).toHaveAttribute('href', 'https://7amzarando.github.io/BenchMax/docs/')
    const repo = screen.getByRole('link', { name: 'GitHub repository' })
    const docs = screen.getByRole('link', { name: 'Documentation' })
    for (const link of [repo, docs]) {
      expect(link).toHaveAttribute('target', '_blank')
      expect(link).toHaveAttribute('rel', 'noreferrer')
    }
  })
})
