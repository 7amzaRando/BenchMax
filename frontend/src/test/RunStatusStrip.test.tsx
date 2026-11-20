import { useEffect } from 'react'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { BenchMaxProvider, useApp } from '@/lib/context'
import { ToastProvider } from '@/components/ui/toast-provider'
import RunStatusStrip from '@/components/RunStatusStrip'
import type { PollResponse } from '@/lib/api'

vi.mock('@/lib/api', () => ({
  pauseRun: vi.fn((id: number) => Promise.resolve({ status: `Run ${id} paused.` })),
  resumeRun: vi.fn((id: number) => Promise.resolve({ status: `Run ${id} resumed.` })),
}))

import * as api from '@/lib/api'

type RunState = 'RUNNING' | 'PAUSED' | 'COMPLETED'

function makePoll(status: RunState): PollResponse {
  return {
    telemetry: {
      cpu_percent: 40, ram_used_gb: 23.5, ram_total_gb: 31.8, ram_percent: 73.7,
      gpu_available: true, gpu_name: 'AMD Radeon RX 7600 XT', gpu_load: 89.3,
      vram_total_mb: 16368, vram_used_mb: 10867, vram_percent: 66.4,
    },
    run_progress: {
      progress: 21 / 164,
      // Must match what backend/ops/stats.py produces: plain text, no markdown.
      status_md: `HumanEval — ${status}  (21/164)`,
      active_task: 'HumanEval',
      status,
      current: 21,
      total: 164,
      avg_tps: 32.1,
      avg_ttft: 1,
      accuracy: '95.2%',
      token_stats: 'Think: 66.8% | Resp: 33.2% | Total: 7060',
      eta: '~29m35s',
    },
    batch_progress: {
      progress: 0, status_md: '', eta: '', summary: [], batch_id: '',
      completed: 0, total: 0, current_benchmark: '',
    },
  } as PollResponse
}

function Harness({ status }: { status: RunState }) {
  const { dispatch } = useApp()
  useEffect(() => {
    dispatch({ type: 'SET_RUN_STATUS', payload: makePoll(status) })
  }, [dispatch, status])
  return <RunStatusStrip runId={5} />
}

function renderStrip(status: RunState) {
  return render(
    <ToastProvider>
      <BenchMaxProvider>
        <Harness status={status} />
      </BenchMaxProvider>
    </ToastProvider>,
  )
}

describe('RunStatusStrip', () => {
  beforeEach(() => {
    vi.mocked(api.pauseRun).mockClear()
    vi.mocked(api.resumeRun).mockClear()
  })

  it('shows the run state once, without literal markdown', async () => {
    renderStrip('RUNNING')
    expect(await screen.findByText('HumanEval')).toBeInTheDocument()
    expect(screen.getByText('RUNNING (21/164)')).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('**')
  })

  it('pauses the active run', async () => {
    renderStrip('RUNNING')
    fireEvent.click(await screen.findByRole('button', { name: 'Pause run' }))
    await waitFor(() => expect(api.pauseRun).toHaveBeenCalledWith(5))
  })

  it('resumes a paused run from the strip', async () => {
    renderStrip('PAUSED')
    fireEvent.click(await screen.findByRole('button', { name: 'Resume run' }))
    await waitFor(() => expect(api.resumeRun).toHaveBeenCalledWith(5, {}))
  })

  it('offers no toggle once the run is terminal', async () => {
    renderStrip('COMPLETED')
    expect(await screen.findByText('HumanEval')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Pause run|Resume run/ })).not.toBeInTheDocument()
  })
})
