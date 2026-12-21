import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { useState } from 'react'
import { RunNotesField } from '@/components/run/RunNotesField'

function Harness() {
  const [value, setValue] = useState('')
  return (
    <>
      <RunNotesField value={value} onChange={setValue} />
      <output data-testid="notes-value">{value}</output>
    </>
  )
}

describe('RunNotesField', () => {
  beforeEach(() => localStorage.clear())

  it('sets KV-cache and batch-size fields via the pickers', () => {
    render(<Harness />)
    fireEvent.change(screen.getByLabelText('KV cache preset'), { target: { value: 'Q8_0' } })
    fireEvent.change(screen.getByLabelText('Batch size preset'), { target: { value: '512' } })
    expect(screen.getByTestId('notes-value').textContent).toBe('KV cache: Q8_0 · Batch size: 512')

    // Re-picking replaces the field rather than duplicating it.
    fireEvent.change(screen.getByLabelText('KV cache preset'), { target: { value: 'F16' } })
    expect(screen.getByTestId('notes-value').textContent).toBe('KV cache: F16 · Batch size: 512')
  })

  it('applies a built-in combo preset in one click', () => {
    render(<Harness />)
    fireEvent.click(screen.getByRole('button', { name: 'KV Q4_0 · Batch 1024' }))
    expect(screen.getByTestId('notes-value').textContent).toBe('KV cache: Q4_0 · Batch size: 1024')
  })

  it('saves a custom preset, applies it later, and can delete it', () => {
    const onChange = vi.fn()
    const { rerender } = render(<RunNotesField value="KV cache: Q8_0 · Batch size: 512" onChange={onChange} />)
    fireEvent.change(screen.getByLabelText('New preset name'), { target: { value: 'Fast setup' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save preset' }))
    expect(screen.getByRole('button', { name: 'Fast setup' })).toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem('benchmax-note-presets') || '[]'))
      .toEqual([{ label: 'Fast setup', text: 'KV cache: Q8_0 · Batch size: 512' }])

    rerender(<RunNotesField value="" onChange={onChange} />)
    fireEvent.click(screen.getByRole('button', { name: 'Fast setup' }))
    expect(onChange).toHaveBeenCalledWith('KV cache: Q8_0 · Batch size: 512')

    fireEvent.click(screen.getByRole('button', { name: 'Delete preset Fast setup' }))
    expect(screen.queryByRole('button', { name: 'Fast setup' })).not.toBeInTheDocument()
  })
})
