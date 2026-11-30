import { render, screen } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import UpdateBanner from '@/components/UpdateBanner'
import { BenchMaxProvider } from '@/lib/context'
import { getVersion } from '@/lib/api'
import type { VersionInfo } from '@/lib/api'

vi.mock('@/lib/api', () => ({ getVersion: vi.fn() }))

const info = (overrides: Partial<VersionInfo> = {}): VersionInfo => ({
  current: '3.0.0', latest: '3.1.0', update_available: true, html_url: null,
  published_at: null, name: null, notes_excerpt: null, download_url: null,
  asset_name: null, asset_size: null, checked_at: 0, ...overrides,
})

describe('UpdateBanner external links', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.mocked(getVersion).mockReset()
  })

  async function renderBanner(overrides: Partial<VersionInfo>) {
    vi.mocked(getVersion).mockResolvedValue(info(overrides))
    render(<BenchMaxProvider><UpdateBanner /></BenchMaxProvider>)
    await screen.findByText('BenchMax v3.1.0 is out')
  }

  it('renders absolute http(s) links with a safe external-link rel', async () => {
    await renderBanner({
      download_url: 'https://github.com/7amzaRando/BenchMax/releases/download/v3.1.0/BenchMax.exe',
      html_url: 'http://github.com/7amzaRando/BenchMax/releases/tag/v3.1.0',
    })
    const download = screen.getByRole('link', { name: 'Download' })
    const notes = screen.getByRole('link', { name: 'Release notes' })
    expect(download).toHaveAttribute('href', 'https://github.com/7amzaRando/BenchMax/releases/download/v3.1.0/BenchMax.exe')
    expect(notes).toHaveAttribute('href', 'http://github.com/7amzaRando/BenchMax/releases/tag/v3.1.0')
    for (const link of [download, notes]) {
      expect(link).toHaveAttribute('target', '_blank')
      expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    }
  })

  it('renders no link for javascript:, data: or relative release URLs', async () => {
    await renderBanner({ download_url: 'javascript:alert(1)', html_url: '/releases/tag/v3.1.0' })
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
    expect(screen.queryByText('Download')).not.toBeInTheDocument()
    expect(screen.queryByText('Release notes')).not.toBeInTheDocument()
  })

  it('drops an unsafe download URL while keeping a safe release-notes URL', async () => {
    await renderBanner({
      download_url: 'data:text/html,<script>alert(1)</script>',
      html_url: 'https://github.com/7amzaRando/BenchMax/releases/tag/v3.1.0',
    })
    expect(screen.queryByRole('link', { name: 'Download' })).not.toBeInTheDocument()
    const notes = screen.getByRole('link', { name: 'Release notes' })
    expect(notes).toHaveAttribute('rel', 'noopener noreferrer')
  })
})
