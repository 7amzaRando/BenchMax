import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import ScheduleDialog from '@/components/ScheduleDialog'
import * as api from '@/lib/api'

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }))

vi.mock('@/lib/api', () => ({
  listSchedules: vi.fn(),
  createSchedule: vi.fn(),
  updateSchedule: vi.fn(),
  deleteSchedule: vi.fn(),
  runScheduleNow: vi.fn(),
}))

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast }),
}))

function scheduleEntry(overrides: Partial<api.ScheduleEntry> = {}): api.ScheduleEntry {
  return {
    id: 1,
    name: null,
    model_name: 'm1',
    benchmark_name: 'HumanEval',
    cron: '0 9 * * *',
    cron_description: 'At 09:00',
    tz: 'UTC',
    enabled: true,
    next_run_at: null,
    last_run_at: null,
    last_run_id: null,
    last_status: null,
    run_count: 0,
    created_at: '2026-12-14T00:00:00Z',
    updated_at: '2026-12-14T00:00:00Z',
    params: {},
    ...overrides,
  }
}

function renderDialog({ open = true, models = ['m1'], benchmarks = ['HumanEval'] }: {
  open?: boolean
  models?: string[]
  benchmarks?: string[]
} = {}) {
  render(
    <ScheduleDialog
      open={open}
      onOpenChange={vi.fn()}
      models={models}
      benchmarks={benchmarks}
      params={{ temperature: 0 }}
    />,
  )
}

describe('ScheduleDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api.listSchedules).mockResolvedValue({ schedules: [] })
  })

  it('renders the plan summary and lists existing schedules when opened', async () => {
    vi.mocked(api.listSchedules).mockResolvedValue({
      schedules: [scheduleEntry({ name: 'Nightly' })],
    })
    renderDialog({ models: ['m1', 'm2'] })
    expect(screen.getByText('Scheduled runs')).toBeInTheDocument()
    expect(screen.getByText(/New schedule — 2 models × 1 benchmark/)).toBeInTheDocument()
    expect(await screen.findByText('Nightly')).toBeInTheDocument()
    expect(screen.getByText('At 09:00')).toBeInTheDocument()
    expect(api.listSchedules).toHaveBeenCalledTimes(1)
  })

  it('does not load schedules while the dialog is closed', () => {
    renderDialog({ open: false })
    expect(api.listSchedules).not.toHaveBeenCalled()
  })

  it('creates a schedule from the form and reloads the list', async () => {
    vi.mocked(api.createSchedule).mockResolvedValue(scheduleEntry())
    renderDialog()
    fireEvent.change(screen.getByPlaceholderText('Nightly quick test'), {
      target: { value: 'Nightly' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Create schedule' }))
    await waitFor(() => expect(api.createSchedule).toHaveBeenCalledWith({
      name: 'Nightly',
      model: 'm1',
      benchmark: 'HumanEval',
      cron: '0 9 * * *',
      tz: 'UTC',
      params: { temperature: 0 },
    }))
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Scheduled 1 run',
      variant: 'success',
    }))
    await waitFor(() => expect(api.listSchedules).toHaveBeenCalledTimes(2))
  })

  it('fans a multi-model plan out into one schedule per model × benchmark pair', async () => {
    vi.mocked(api.createSchedule).mockResolvedValue(scheduleEntry())
    renderDialog({ models: ['m1', 'm2'], benchmarks: ['HumanEval', 'MMLU-Pro'] })
    fireEvent.click(screen.getByRole('button', { name: 'Create schedule' }))
    await waitFor(() => expect(api.createSchedule).toHaveBeenCalledTimes(4))
    expect(api.createSchedule).toHaveBeenNthCalledWith(1, expect.objectContaining({
      name: 'Scheduled run — m1 / HumanEval',
    }))
    expect(api.createSchedule).toHaveBeenNthCalledWith(4, expect.objectContaining({
      name: 'Scheduled run — m2 / MMLU-Pro',
    }))
  })
})
