import { useEffect } from 'react'
import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, beforeEach } from 'vitest'
import { BenchMaxProvider, useApp } from '@/lib/context'
import type { PollResponse } from '@/lib/api'
import { DockerNoticeDialog } from '@/components/DockerNoticeDialog'

type DockerNotice = NonNullable<PollResponse['docker_notice']>

const notice: DockerNotice = {
  run_id: 175,
  benchmark: 'Aider Polyglot',
  model: 'groot-19b',
  message: 'Run #175 (Aider Polyglot) was stopped because Docker is unavailable.',
  at: '2026-12-07T18:00:00',
}

function Harness({ value }: { value: DockerNotice }) {
  const { dispatch } = useApp()
  useEffect(() => {
    dispatch({
      type: 'SET_RUN_STATUS',
      payload: { docker_notice: value } as unknown as PollResponse,
    })
  }, [dispatch, value])
  return <DockerNoticeDialog />
}

describe('DockerNoticeDialog', () => {
  beforeEach(() => localStorage.clear())

  it('shows the notice with benchmark and model details', async () => {
    render(<BenchMaxProvider><Harness value={notice} /></BenchMaxProvider>)
    expect(await screen.findByText('Docker unavailable')).toBeInTheDocument()
    expect(screen.getByText(notice.message)).toBeInTheDocument()
    expect(screen.getByText(/Aider Polyglot · Model: groot-19b/)).toBeInTheDocument()
  })

  it('dismissal persists per run id across remounts', async () => {
    const first = render(<BenchMaxProvider><Harness value={notice} /></BenchMaxProvider>)
    fireEvent.click(await screen.findByRole('button', { name: 'Dismiss' }))
    expect(JSON.parse(localStorage.getItem('bm_docker_notice_dismissed') || '[]')).toContain(175)
    first.unmount()

    render(<BenchMaxProvider><Harness value={notice} /></BenchMaxProvider>)
    expect(screen.queryByText('Docker unavailable')).not.toBeInTheDocument()
  })

  it('a different run id shows a new popup', async () => {
    render(<BenchMaxProvider><Harness value={{ ...notice, run_id: 176 }} /></BenchMaxProvider>)
    expect(await screen.findByText('Docker unavailable')).toBeInTheDocument()
  })
})
