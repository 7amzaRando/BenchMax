import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import ExportFormatSelect from '@/components/ui/export-format-select'

describe('ExportFormatSelect', () => {
  it('offers the four full export formats and reports typed changes', () => {
    const onChange = vi.fn()
    render(<ExportFormatSelect value="CSV" onChange={onChange} ariaLabel="Export format" />)
    const select = screen.getByRole('combobox', { name: 'Export format' })
    expect(Array.from(select.querySelectorAll('option')).map(o => o.textContent)).toEqual(['CSV', 'JSON', 'Excel', 'Markdown'])
    fireEvent.change(select, { target: { value: 'XLSX' } })
    expect(onChange).toHaveBeenCalledWith('XLSX')
  })

  it('supports a narrowed format list for Markdown-unaware exports', () => {
    const onChange = vi.fn()
    render(
      <ExportFormatSelect
        compact value="JSON" onChange={onChange} ariaLabel="Selected export format"
        formats={[{ value: 'CSV', label: 'CSV' }, { value: 'JSON', label: 'JSON' }, { value: 'XLSX', label: 'Excel' }]}
      />,
    )
    const select = screen.getByRole('combobox', { name: 'Selected export format' })
    expect(Array.from(select.querySelectorAll('option')).map(o => o.textContent)).toEqual(['CSV', 'JSON', 'Excel'])
    // Assert the selected, user-visible value rather than a styling class.
    expect(select).toHaveValue('JSON')
    expect((select as HTMLSelectElement).selectedOptions[0]).toHaveTextContent('JSON')
    fireEvent.change(select, { target: { value: 'XLSX' } })
    expect(onChange).toHaveBeenCalledWith('XLSX')
    // Controlled component: the visible value stays the one supplied by the parent.
    expect(select).toHaveValue('JSON')
  })
})
