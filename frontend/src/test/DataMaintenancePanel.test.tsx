import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import DataMaintenancePanel from '@/components/DataMaintenancePanel'
import * as api from '@/lib/api'
import type { MaintenanceOverview } from '@/lib/api'

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }))

vi.mock('@/lib/api', () => ({
  getMaintenanceOverview: vi.fn(),
  runMaintenance: vi.fn(),
}))

vi.mock('@/components/ui/toast-provider', () => ({
  useToast: () => ({ toast }),
}))

const overview: MaintenanceOverview = {
  generated_at: '2026-11-30T10:00:00Z',
  database: { size_bytes: 2048, reclaimable_bytes: 512, run_rows: 3, result_rows: 42, telemetry_rows: 10, error: null },
  backups: { items: [{ name: 'benchmax.db.bak-2026-11-29' }], total_bytes: 1024, error: null },
  exports: { count: 7, total_bytes: 2048, newest: '2026-11-29T00:00:00Z', error: null },
  logs: { count: 2, total_bytes: 4096, error: null },
  hf_cache: { exists: true, size_bytes: 16384, incomplete_count: 1, incomplete_bytes: 768, error: null },
}

describe('DataMaintenancePanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api.getMaintenanceOverview).mockResolvedValue(overview)
    vi.mocked(api.runMaintenance).mockResolvedValue({ status: 'ok', reason: 'Done.' })
  })

  it('loads the overview only on an explicit click and shows labelled metrics', async () => {
    render(<DataMaintenancePanel />)
    expect(api.getMaintenanceOverview).not.toHaveBeenCalled()
    expect(screen.queryByText('Storage overview')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Load storage overview' }))
    await waitFor(() => expect(api.getMaintenanceOverview).toHaveBeenCalledTimes(1))
    expect(await screen.findByText('Storage overview')).toBeInTheDocument()
    expect(screen.getAllByText('2 KB').length).toBeGreaterThan(0)
    expect(screen.getByText('512 B')).toBeInTheDocument()
    expect(screen.getByText(/1 files \/ 768 B/)).toBeInTheDocument()
    expect(screen.getByText('Refresh')).toBeInTheDocument()
  })

  it('marks an unavailable section explicitly instead of showing blank values', async () => {
    vi.mocked(api.getMaintenanceOverview).mockResolvedValueOnce({
      ...overview,
      hf_cache: { error: 'PermissionError: cache unreadable' },
    })
    render(<DataMaintenancePanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Load storage overview' }))
    expect(await screen.findByText(/Unavailable — PermissionError: cache unreadable/)).toBeInTheDocument()
  })

  it('refuses to confirm prune_exports before a preview in the same session', async () => {
    vi.mocked(api.runMaintenance).mockResolvedValue({ dry_run: true, removed: ['old.csv'], freed_bytes: 128 })
    render(<DataMaintenancePanel />)
    const confirm = screen.getByRole('button', { name: 'Confirm prune exports' })
    expect(confirm).toBeDisabled()
    expect(api.runMaintenance).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Preview prune exports' }))
    await waitFor(() => expect(api.runMaintenance).toHaveBeenCalledWith('prune_exports', { keep: 50, confirm: false }))
    expect(confirm).toBeEnabled()

    fireEvent.click(confirm)
    await waitFor(() => expect(api.runMaintenance).toHaveBeenCalledWith('prune_exports', { keep: 50, confirm: true, dry_run: false }))
    expect(api.runMaintenance).toHaveBeenCalledTimes(2)

    fireEvent.click(screen.getByRole('button', { name: 'Preview prune backups' }))
    await waitFor(() => expect(api.runMaintenance).toHaveBeenCalledWith('prune_backups', { keep: 1, confirm: false }))
    fireEvent.click(screen.getByRole('button', { name: 'Confirm prune backups' }))
    await waitFor(() => expect(api.runMaintenance).toHaveBeenCalledWith('prune_backups', { keep: 1, confirm: true, dry_run: false }))
  })

  it('invalidates a preview when the keep count changes', async () => {
    vi.mocked(api.runMaintenance).mockResolvedValue({ dry_run: true, kept: 50, removed: [] })
    render(<DataMaintenancePanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Preview prune exports' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm prune exports' })).toBeEnabled())

    fireEvent.change(screen.getByLabelText('Keep newest exports'), { target: { value: '5' } })
    expect(screen.getByRole('button', { name: 'Confirm prune exports' })).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: 'Preview prune exports' }))
    await waitFor(() => expect(api.runMaintenance).toHaveBeenLastCalledWith('prune_exports', { keep: 5, confirm: false }))
  })

  it('sends dry_run then confirm for CLI-backed actions', async () => {
    vi.mocked(api.runMaintenance).mockResolvedValue({ status: 'ok', reason: '', saved_bytes: 1024 })
    render(<DataMaintenancePanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Preview HF cache prune' }))
    await waitFor(() => expect(api.runMaintenance).toHaveBeenCalledWith('hf_prune', { dry_run: true }))
    fireEvent.click(screen.getByRole('button', { name: 'Confirm HF cache prune' }))
    await waitFor(() => expect(api.runMaintenance).toHaveBeenCalledWith('hf_prune', { dry_run: false, confirm: true }))
  })

  it('does not unlock confirm when a preview reports a failure', async () => {
    vi.mocked(api.runMaintenance).mockResolvedValueOnce({ status: 'unavailable', reason: 'HF CLI missing' })
    render(<DataMaintenancePanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Preview HF cache prune' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Unavailable — HF CLI missing')
    expect(screen.getByRole('button', { name: 'Confirm HF cache prune' })).toBeDisabled()
  })

  it('shows an error toast and inline failure when an action fails', async () => {
    vi.mocked(api.runMaintenance).mockRejectedValueOnce(new Error('server exploded'))
    render(<DataMaintenancePanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Reclaim database space' }))
    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Maintenance action failed',
      variant: 'error',
    })))
    expect(screen.getByText(/server exploded/)).toBeInTheDocument()
  })

  it('shows the missing-CLI reason for an unavailable HF prune result', async () => {
    vi.mocked(api.runMaintenance).mockResolvedValueOnce({
      status: 'unavailable',
      reason: 'HuggingFace CLI not found: C:\\BenchMax\\.venv\\Scripts\\hf.exe',
    })
    render(<DataMaintenancePanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Preview HF cache prune' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Unavailable — HuggingFace CLI not found')
  })
})
