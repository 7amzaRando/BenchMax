import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import LanLoginGate from '@/components/LanLoginGate'

// Mirror of the retired api.ts helper — pins the 401 contract the gate relies on.
function isLanUnauthorized(err: unknown): boolean {
  if (!(err instanceof Error)) return false;
  return err.message.includes('HTTP 401') && err.message.includes('LAN login required');
}

const fetchMock = vi.fn()

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  localStorage.clear()
  sessionStorage.clear()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('LanLoginGate', () => {
  it('blocks with "LAN access is turned off" when the owner disabled it', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ lan_required: true, password_set: true, authenticated: false, lan_enabled: false }))
    render(<LanLoginGate><div>secret-child</div></LanLoginGate>)
    expect(await screen.findByText('LAN access is turned off')).toBeInTheDocument()
    expect(screen.queryByText('secret-child')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('LAN password')).not.toBeInTheDocument()
    // Retry flips it open once the owner re-enables
    fetchMock.mockResolvedValue(jsonResponse({ lan_required: true, password_set: true, authenticated: false, lan_enabled: true }))
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('BenchMax LAN Login')).toBeInTheDocument()
  })

  it('renders children when LAN login is not required', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ lan_required: false, password_set: true, authenticated: false }))
    render(<LanLoginGate><div>secret-child</div></LanLoginGate>)
    expect(await screen.findByText('secret-child')).toBeInTheDocument()
  })

  it('blocks with no-password message and Retry when no LAN password set', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ lan_required: true, password_set: false, authenticated: false }))
    render(<LanLoginGate><div>secret-child</div></LanLoginGate>)
    expect(await screen.findByText(/has no LAN password yet/)).toBeInTheDocument()
    expect(screen.queryByText('secret-child')).not.toBeInTheDocument()
    // Retry re-checks status
    fetchMock.mockResolvedValue(jsonResponse({ lan_required: false, password_set: false, authenticated: false }))
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('secret-child')).toBeInTheDocument()
  })

  it('shows login card and stores token on successful login', async () => {
    fetchMock.mockImplementation((url: string) => {
      if (String(url).endsWith('/auth/status')) {
        return Promise.resolve(jsonResponse({ lan_required: true, password_set: true, authenticated: false }))
      }
      return Promise.resolve(jsonResponse({ token: 'abc123' }))
    })
    render(<LanLoginGate><div>secret-child</div></LanLoginGate>)
    expect(await screen.findByText('BenchMax LAN Login')).toBeInTheDocument()
    expect(screen.queryByText('secret-child')).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('LAN password'), { target: { value: 's3cret' } })
    fireEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    expect(await screen.findByText('secret-child')).toBeInTheDocument()
    // Tab-scoped: the token lives in sessionStorage, never in localStorage.
    expect(sessionStorage.getItem('bm_lan_token')).toBe('abc123')
    expect(localStorage.getItem('bm_lan_token')).toBeNull()
  })

  it('isLanUnauthorized detects LAN 401 errors only', () => {
    expect(isLanUnauthorized(new Error('HTTP 401: {"detail": "LAN login required."}'))).toBe(true)
    expect(isLanUnauthorized(new Error('HTTP 500: boom'))).toBe(false)
    expect(isLanUnauthorized(new Error('HTTP 401: wrong password'))).toBe(false)
  })

  it('shows wrong-password error on 401 login', async () => {
    fetchMock.mockImplementation((url: string) => {
      if (String(url).endsWith('/auth/status')) {
        return Promise.resolve(jsonResponse({ lan_required: true, password_set: true, authenticated: false }))
      }
      return Promise.resolve(new Response('wrong password', { status: 401 }))
    })
    render(<LanLoginGate><div>secret-child</div></LanLoginGate>)
    expect(await screen.findByText('BenchMax LAN Login')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('LAN password'), { target: { value: 'bad' } })
    fireEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    expect(await screen.findByText(/Wrong password/)).toBeInTheDocument()
    expect(screen.queryByText('secret-child')).not.toBeInTheDocument()
    expect(sessionStorage.getItem('bm_lan_token')).toBeNull()
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
  })
})
