import { useEffect } from 'react'
import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import TopBar from '@/components/TopBar'
import ShortcutsDialog from '@/components/ShortcutsDialog'
import { BenchMaxProvider, useAppDispatch, type Action } from '@/lib/context'

function Setup({ actions }: { actions: Action[] }) {
  const dispatch = useAppDispatch()
  useEffect(() => {
    for (const action of actions) dispatch(action)
  }, [dispatch, actions])
  return null
}

function renderTopBar({ actions = [], withShortcuts = false, onMenu = vi.fn() }: {
  actions?: Action[]
  withShortcuts?: boolean
  onMenu?: () => void
} = {}) {
  render(
    <BenchMaxProvider>
      <Setup actions={actions} />
      <TopBar onMenu={onMenu} />
      {withShortcuts && <ShortcutsDialog />}
    </BenchMaxProvider>,
  )
  return { onMenu }
}

describe('TopBar', () => {
  it('shows the active tab title and description, and opens the navigation menu', () => {
    const { onMenu } = renderTopBar()
    expect(screen.getByRole('heading', { level: 1, name: 'Connection' })).toBeInTheDocument()
    expect(screen.getByText('Providers, models, datasets & Docker sandbox')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Open navigation' }))
    expect(onMenu).toHaveBeenCalledTimes(1)
  })

  it('follows the active tab', () => {
    renderTopBar({ actions: [{ type: 'SET_ACTIVE_TAB', payload: 'history' }] })
    expect(screen.getByRole('heading', { level: 1, name: 'History & Results' })).toBeInTheDocument()
    expect(screen.getByText('Runs, per-sample analysis, diffs & exports')).toBeInTheDocument()
  })

  it('reports the model connection state', () => {
    renderTopBar()
    expect(screen.getByText('Model offline')).toBeInTheDocument()
  })

  it('reports a connected model', () => {
    renderTopBar({ actions: [{ type: 'SET_CONNECTION', payload: { connected: true } }] })
    expect(screen.getByText('Model connected')).toBeInTheDocument()
  })

  it('draws the CPU/GPU sparkline from polled data', () => {
    renderTopBar({
      actions: [{
        type: 'SET_SPARK_DATA',
        payload: [{ cpu: 10, gpu: 4 }, { cpu: 20, gpu: 9 }, { cpu: 42, gpu: 8 }],
      }],
    })
    expect(screen.getByText('CPU')).toBeInTheDocument()
    expect(screen.getByText('GPU')).toBeInTheDocument()
    expect(screen.getByText('42%')).toBeInTheDocument()
    expect(screen.getByText('8%')).toBeInTheDocument()
  })

  it('hides the sparkline while telemetry is paused', () => {
    renderTopBar({
      actions: [
        { type: 'SET_SPARK_DATA', payload: [{ cpu: 10, gpu: 4 }, { cpu: 20, gpu: 9 }, { cpu: 42, gpu: 8 }] },
        { type: 'SET_TELEMETRY_PAUSED', payload: true },
      ],
    })
    expect(screen.queryByText('CPU')).not.toBeInTheDocument()
    expect(screen.queryByText('GPU')).not.toBeInTheDocument()
  })

  it('opens the shortcuts dialog from its button', () => {
    renderTopBar({ withShortcuts: true })
    expect(screen.queryByRole('dialog', { name: 'Keyboard shortcuts' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByTitle('Shortcuts (?)'))
    expect(screen.getByRole('dialog', { name: 'Keyboard shortcuts' })).toBeInTheDocument()
  })
})
