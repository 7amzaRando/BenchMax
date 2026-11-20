import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, beforeEach } from 'vitest'
import { BenchMaxProvider, useApp, DEFAULT_SETTINGS } from '@/lib/context'

function Consumer() {
  const { state, dispatch } = useApp()
  return (
    <div>
      <span data-testid="hwLen">{state.hardwareHistory.length}</span>
      <span data-testid="hwTick">{state.hardwareTick}</span>
      <span data-testid="hwFirstT">{state.hardwareHistory[0]?.t ?? 'none'}</span>
      <span data-testid="hwLastT">{state.hardwareHistory[state.hardwareHistory.length - 1]?.t ?? 'none'}</span>
      <span data-testid="temperature">{state.settings.runDefaults.temperature}</span>
      <span data-testid="maxTokens">{state.settings.runDefaults.maxTokens}</span>
      <span data-testid="systemPrompt">{state.settings.runDefaults.systemPrompt}</span>
      <span data-testid="runPollMs">{state.settings.runPollMs}</span>
      <span data-testid="exportFormat">{state.settings.exportFormat}</span>
      <span data-testid="refresh">{state.historyRefreshKey}</span>
      <button data-testid="burst" onClick={() => {
        for (let i = 0; i < 160; i++) {
          dispatch({ type: 'APPEND_HARDWARE_TICK', payload: { cpu: i, ram: i, gpu: i, vram: i } })
        }
      }}>burst</button>
      <button data-testid="oneTick" onClick={() => dispatch({ type: 'APPEND_HARDWARE_TICK', payload: { cpu: 1, ram: 2, gpu: 3, vram: 4 } })}>tick</button>
      <button data-testid="setTemp" onClick={() => dispatch({ type: 'SET_SETTINGS', payload: { runDefaults: { temperature: 1.5 } } })}>set-temp</button>
      <button data-testid="setPollAndTokens" onClick={() => dispatch({ type: 'SET_SETTINGS', payload: { runPollMs: 9000, runDefaults: { maxTokens: 4096 } } })}>set-poll-tokens</button>
      <button data-testid="reset" onClick={() => dispatch({ type: 'RESET_SETTINGS' })}>reset</button>
      <button data-testid="refreshBtn" onClick={() => dispatch({ type: 'INCREMENT_HISTORY_REFRESH' })}>refresh</button>
    </div>
  )
}

function renderConsumer() {
  return render(<BenchMaxProvider><Consumer /></BenchMaxProvider>)
}

describe('reducer edge cases', () => {
  beforeEach(() => { localStorage.clear() })

  it('APPEND_HARDWARE_TICK grows then caps history at 150 entries', () => {
    renderConsumer()
    fireEvent.click(screen.getByTestId('burst'))
    expect(screen.getByTestId('hwLen').textContent).toBe('150')
    expect(screen.getByTestId('hwTick').textContent).toBe('160')
    // Oldest ticks are evicted: first retained t should be 10 (0–9 dropped).
    expect(screen.getByTestId('hwFirstT').textContent).toBe('10')
    expect(screen.getByTestId('hwLastT').textContent).toBe('159')
  })

  it('APPEND_HARDWARE_TICK stamps monotonically increasing t values', () => {
    renderConsumer()
    fireEvent.click(screen.getByTestId('oneTick'))
    fireEvent.click(screen.getByTestId('oneTick'))
    expect(screen.getByTestId('hwLen').textContent).toBe('2')
    expect(screen.getByTestId('hwTick').textContent).toBe('2')
    expect(screen.getByTestId('hwFirstT').textContent).toBe('0')
    expect(screen.getByTestId('hwLastT').textContent).toBe('1')
  })

  it('SET_SETTINGS merges nested runDefaults instead of replacing them', () => {
    renderConsumer()
    fireEvent.click(screen.getByTestId('setTemp'))
    expect(screen.getByTestId('temperature').textContent).toBe('1.5')
    // Untouched runDefaults keys keep their defaults.
    expect(screen.getByTestId('maxTokens').textContent).toBe(String(DEFAULT_SETTINGS.runDefaults.maxTokens))
    expect(screen.getByTestId('systemPrompt').textContent).toBe(DEFAULT_SETTINGS.runDefaults.systemPrompt)
  })

  it('SET_SETTINGS applies top-level keys and nested runDefaults together', () => {
    renderConsumer()
    fireEvent.click(screen.getByTestId('setPollAndTokens'))
    expect(screen.getByTestId('runPollMs').textContent).toBe('9000')
    expect(screen.getByTestId('maxTokens').textContent).toBe('4096')
    // Format untouched.
    expect(screen.getByTestId('exportFormat').textContent).toBe(DEFAULT_SETTINGS.exportFormat)
  })

  it('RESET_SETTINGS restores defaults after mutations', () => {
    renderConsumer()
    fireEvent.click(screen.getByTestId('setPollAndTokens'))
    fireEvent.click(screen.getByTestId('setTemp'))
    fireEvent.click(screen.getByTestId('reset'))
    expect(screen.getByTestId('temperature').textContent).toBe(String(DEFAULT_SETTINGS.runDefaults.temperature))
    expect(screen.getByTestId('maxTokens').textContent).toBe(String(DEFAULT_SETTINGS.runDefaults.maxTokens))
    expect(screen.getByTestId('runPollMs').textContent).toBe(String(DEFAULT_SETTINGS.runPollMs))
    expect(screen.getByTestId('exportFormat').textContent).toBe(DEFAULT_SETTINGS.exportFormat)
  })

  it('INCREMENT_HISTORY_REFRESH bumps the counter by one per dispatch', () => {
    renderConsumer()
    expect(screen.getByTestId('refresh').textContent).toBe('0')
    fireEvent.click(screen.getByTestId('refreshBtn'))
    fireEvent.click(screen.getByTestId('refreshBtn'))
    fireEvent.click(screen.getByTestId('refreshBtn'))
    expect(screen.getByTestId('refresh').textContent).toBe('3')
  })
})
