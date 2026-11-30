import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { CopyButton } from '@/components/ui/copy-button'
import { downloadAuthorized } from '@/lib/api'

const originalClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
const originalCreate = URL.createObjectURL
const originalRevoke = URL.revokeObjectURL

afterEach(() => {
  vi.unstubAllGlobals()
  if (originalClipboard) Object.defineProperty(navigator, 'clipboard', originalClipboard)
  URL.createObjectURL = originalCreate
  URL.revokeObjectURL = originalRevoke
  vi.restoreAllMocks()
})

function stubClipboard(value: unknown) {
  Object.defineProperty(navigator, 'clipboard', { value, configurable: true })
}

describe('CopyButton failure feedback', () => {
  it('surfaces a plain-HTTP clipboard outage as an aria-live error', async () => {
    stubClipboard(undefined)
    render(<CopyButton value="secret" />)
    fireEvent.click(screen.getByRole('button', { name: 'Copy to clipboard' }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/^Copy failed — Clipboard unavailable on this page/)
    expect(alert).toHaveAttribute('aria-live', 'assertive')
  })

  it('surfaces a rejected writeText with the underlying reason', async () => {
    stubClipboard({ writeText: vi.fn().mockRejectedValue(new Error('permission denied')) })
    render(<CopyButton value="secret" />)
    fireEvent.click(screen.getByRole('button', { name: 'Copy to clipboard' }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Copy failed — permission denied'))
  })

  it('shows a check mark on success', async () => {
    stubClipboard({ writeText: vi.fn().mockResolvedValue(undefined) })
    render(<CopyButton value="secret" />)
    fireEvent.click(screen.getByRole('button', { name: 'Copy to clipboard' }))
    expect(await screen.findByText('✓')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('downloadAuthorized filename sanitization', () => {
  function stubDownload(header: string) {
    let downloaded = ''
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) { downloaded = this.download })
    URL.createObjectURL = vi.fn(() => 'blob:test') as any
    URL.revokeObjectURL = vi.fn() as any
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      headers: new Headers(header ? { 'content-disposition': header } : {}),
      blob: async () => new Blob(['x']),
    }))
    return () => downloaded
  }

  it('reduces a malicious Content-Disposition to a plain basename', async () => {
    const read = stubDownload('attachment; filename="../../..\\evil.txt"')
    await downloadAuthorized('/export/history', 'all_history.csv')
    expect(read()).toBe('evil.txt')
  })

  it('sanitizes the fallback filename when the server sends no header', async () => {
    const read = stubDownload('')
    await downloadAuthorized('/export/history', '..\\..\\report.csv')
    expect(read()).toBe('report.csv')
  })
})
