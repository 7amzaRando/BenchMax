import { useState, useEffect, useMemo, useRef } from 'react'
import * as api from '@/lib/api'
import { useToast } from '@/components/ui/toast-provider'
import type { ExportFormatValue } from '@/components/ui/export-format-select'

type SetLoadError = (message: string | null) => void

/** Batch-summary and side-by-side comparison panels of the analysis pane. */
export function useBatchComparison(setLoadError: SetLoadError) {
  const { toast } = useToast()
  const [batchId, setBatchId] = useState('')
  const [batchSummary, setBatchSummary] = useState<api.BatchSummary | null>(null)
  const [compareIds, setCompareIds] = useState('')
  const [comparison, setComparison] = useState<api.ComparisonResult | null>(null)
  const mountedRef = useRef(true)
  // Sequence guards: a slow earlier batch/compare response must not
  // overwrite a newer selection (mountedRef alone doesn't prevent that).
  const batchSeqRef = useRef(0)
  const compareSeqRef = useRef(0)
  useEffect(() => {
    // StrictMode remount: set it back on the second setup, or every guarded
    // async result is dropped in dev.
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])

  async function loadBatch(id?: string) {
    const bid = (id || batchId).trim()
    if (!bid) return
    if (id) setBatchId(bid)
    setLoadError(null)
    const seq = ++batchSeqRef.current
    try {
      const d = await api.loadBatchSummary(bid)
      if (mountedRef.current && seq === batchSeqRef.current) {
        setBatchSummary(d)
        setTimeout(() => { document.querySelector('#batch-summary')?.scrollIntoView({ behavior: 'smooth', block: 'center' }) }, 100)
      }
    } catch { if (seq === batchSeqRef.current) setLoadError('Failed to load batch') }
  }

  async function handleCompare() {
    if (!compareIds.trim()) return
    setLoadError(null)
    const seq = ++compareSeqRef.current
    try {
      const d = await api.loadComparison(compareIds)
      if (mountedRef.current && seq === compareSeqRef.current) setComparison(d)
    } catch { if (seq === compareSeqRef.current) setLoadError('Failed to compare') }
  }

  /** Compare the current row selection (ids sorted so the request is stable). */
  function compareSelected(ids: Set<number>) {
    const joined = [...ids].sort((a, b) => a - b).join(',')
    if (!joined) return
    setCompareIds(joined)
    setLoadError(null)
    const seq = ++compareSeqRef.current
    api.loadComparison(joined)
      .then(d => { if (mountedRef.current && seq === compareSeqRef.current) setComparison(d) })
      .catch(() => { if (seq === compareSeqRef.current) setLoadError('Failed to compare') })
  }

  function handleExportComparison(format: ExportFormatValue) {
    api.downloadAuthorized(
      `/export/comparison?run_ids=${encodeURIComponent(compareIds)}&format=${format === 'MD' ? 'CSV' : format}`,
      `comparison.${format === 'XLSX' ? 'xlsx' : format === 'MD' ? 'csv' : format.toLowerCase()}`,
    ).catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
  }

  const comparisonData = useMemo(() => {
    if (!comparison) return null
    // Merge the three frames by Run ID into one dense table.
    const byId = new Map<string, api.ComparisonRow>()
    const mergeRows = (rows?: api.ComparisonRow[]) => (rows ?? []).forEach(r => {
      const key = String(r?.['Run ID'] ?? r?.Run ?? '')
      byId.set(key, { ...(byId.get(key) ?? {}), ...r })
    })
    mergeRows(comparison.accuracy)
    mergeRows(comparison.latency)
    mergeRows(comparison.tokens)
    return [...byId.values()]
  }, [comparison])

  /** Drop the batch/comparison panels (used when all history is cleared). */
  function reset() {
    setBatchSummary(null)
    setComparison(null)
  }

  return { batchId, setBatchId, batchSummary, loadBatch, compareIds, setCompareIds, comparison, comparisonData, handleCompare, compareSelected, handleExportComparison, reset }
}

export type BatchComparisonController = ReturnType<typeof useBatchComparison>
