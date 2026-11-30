import { cn } from '@/lib/utils'

export type ExportFormatValue = 'CSV' | 'JSON' | 'XLSX' | 'MD'

const ALL_FORMATS: { value: ExportFormatValue; label: string }[] = [
  { value: 'CSV', label: 'CSV' },
  { value: 'JSON', label: 'JSON' },
  { value: 'XLSX', label: 'Excel' },
  { value: 'MD', label: 'Markdown' },
]

/** Shared export-format picker used by the History tab's three export bars.
 *  `formats` narrows the choices for exports that don't support Markdown. */
export default function ExportFormatSelect<T extends ExportFormatValue>({
  value,
  onChange,
  formats = ALL_FORMATS as { value: T; label: string }[],
  compact = false,
  ariaLabel,
}: {
  value: T
  onChange: (value: T) => void
  formats?: { value: T; label: string }[]
  compact?: boolean
  ariaLabel?: string
}) {
  return (
    <select
      className={cn(
        'text-xs rounded-md border bg-card px-2',
        compact ? 'h-6 px-1' : 'h-8 rounded-lg',
      )}
      aria-label={ariaLabel}
      value={value}
      onChange={e => onChange(e.target.value as T)}
    >
      {formats.map(f => <option key={f.value} value={f.value}>{f.label}</option>)}
    </select>
  )
}
