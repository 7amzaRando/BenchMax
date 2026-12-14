import { Fragment } from 'react'
import { Button } from '@/components/ui/button'
import ExportFormatSelect, { type ExportFormatValue } from '@/components/ui/export-format-select'

export interface RunSummaryCardProps {
  summaryPairs: { title?: string; pairs: [string, string][] }
  exportFormat: ExportFormatValue
  onExportFormatChange: (value: ExportFormatValue) => void
  exportBusy: boolean
  onExport: () => void
}

/** Run summary key/value grid + the run export controls. */
export function RunSummaryCard({ summaryPairs, exportFormat, onExportFormatChange, exportBusy, onExport }: RunSummaryCardProps) {
  return (
    <>
      <div className="rounded-lg border bg-muted/30 p-3">
        {summaryPairs.title && <div className="text-sm font-semibold">{summaryPairs.title}</div>}
        {summaryPairs.pairs.length > 0 ? (
          <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs leading-relaxed">
            {summaryPairs.pairs.map(([k, v], i) => (
              <Fragment key={i}>
                <dt className="text-muted-foreground whitespace-nowrap">{k || '·'}</dt>
                <dd className="font-medium break-words">{v}</dd>
              </Fragment>
            ))}
          </dl>
        ) : !summaryPairs.title ? <span className="text-xs text-muted-foreground">No data</span> : null}
      </div>
      <div className="flex gap-2">
        <ExportFormatSelect value={exportFormat} onChange={onExportFormatChange} />
        <Button variant="outline" size="sm" loading={exportBusy} loadingText="Exporting…" onClick={onExport}>Export run</Button>
      </div>
    </>
  )
}
