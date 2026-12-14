import { useState } from 'react'
import * as api from '@/lib/api'
import { sanitizeSettingsPatch, type Action, type Settings } from '@/lib/context'
import { Spinner } from '@/components/ui/spinner'
import { CopyButton } from '@/components/ui/copy-button'
import DataMaintenancePanel from '@/components/DataMaintenancePanel'
import { Section, type ToastFn } from './primitives'

export function DataSection({ settings, dispatch, toast }: { settings: Settings; dispatch: (action: Action) => void; toast: ToastFn }) {
  const [storage, setStorage] = useState<api.StorageLocations | null>(null)
  const [storageLoading, setStorageLoading] = useState(false)
  const [storageOpening, setStorageOpening] = useState<string | null>(null)

  const showStorage = () => {
    setStorageLoading(true)
    api.getStorageLocations()
      .then(r => setStorage(r))
      .catch(err => toast({ title: 'Could not load storage locations', description: String(err?.message || err), variant: 'error' }))
      .finally(() => setStorageLoading(false))
  }

  const openStorage = (loc: api.StorageLocation) => {
    setStorageOpening(loc.key)
    api.openStorageFolder(loc.key)
      .then(() => toast({ title: 'Folder opened', description: loc.label, variant: 'success' }))
      .catch(err => toast({
        title: 'Could not open folder',
        description: String(err?.message || err).includes('403')
          ? 'Open folders from the server machine itself.'
          : String(err?.message || err),
        variant: 'error',
      }))
      .finally(() => setStorageOpening(null))
  }

  return (
    <Section id="data" title="Data" desc="Your runs and settings live under the server's BenchMax data folder." hint="Back up by stopping the server and copying the database file shown below. Deleting runs happens on the History tab, where each row can be reviewed first.">
      <div className="flex flex-wrap items-center gap-2">
        <button
          onClick={() => {
            api.downloadAuthorized(`/export/history?format=${settings.exportFormat}`, `all_history.${settings.exportFormat === 'XLSX' ? 'xlsx' : settings.exportFormat.toLowerCase()}`)
              .catch(err => toast({ title: 'Export failed', description: String(err?.message || err), variant: 'error' }))
          }}
          className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)]"
        >
          Download full history ({settings.exportFormat})
        </button>
        <button
          onClick={() => {
            try {
              const blob = new Blob([JSON.stringify(settings, null, 2)], { type: 'application/json' })
              const url = URL.createObjectURL(blob)
              const a = document.createElement('a')
              a.href = url
              a.download = 'benchmax-settings.json'
              a.click()
              URL.revokeObjectURL(url)
              toast({ title: 'Settings exported', description: 'Keep the file to restore or share this setup.', variant: 'success' })
            } catch {
              toast({ title: 'Export failed', description: 'Could not build the settings file.', variant: 'error' })
            }
          }}
          className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted"
        >
          Export settings
        </button>
        <label className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted cursor-pointer">
          Import settings
          <input
            type="file" accept="application/json" className="hidden"
            aria-label="Import settings file"
            onChange={e => {
              const f = e.target.files?.[0]
              e.target.value = ''
              if (!f) return
              const reader = new FileReader()
              reader.onload = () => {
                try {
                  const parsed = JSON.parse(String(reader.result)) as Record<string, unknown>
                  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('not an object')
                  // Validate/clamp every key before it reaches state — an
                  // import file may be hand-edited or corrupt.
                  const patch = sanitizeSettingsPatch(parsed)
                  if (!Object.keys(patch).length) throw new Error('no valid BenchMax settings keys found')
                  dispatch({ type: 'SET_SETTINGS', payload: patch })
                  const url = patch.providerUrl
                  if (typeof url === 'string' && url) {
                    dispatch({ type: 'SET_CONNECTION', payload: { apiUrl: url } })
                  }
                  toast({ title: 'Settings imported', description: `Applied from ${f.name}.`, variant: 'success' })
                } catch (err) {
                  toast({ title: 'Import failed', description: err instanceof Error && err.message.includes('BenchMax') ? 'No valid BenchMax settings keys found in that file.' : `${f.name} is not a BenchMax settings file.`, variant: 'error' })
                }
              }
              reader.readAsText(f)
            }}
          />
        </label>
        <button
          onClick={() => { dispatch({ type: 'RESET_SETTINGS' }); toast({ title: 'Settings reset', description: 'All defaults restored.', variant: 'success' }) }}
          className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted"
        >
          Reset all settings
        </button>
        <button
          onClick={showStorage}
          disabled={storageLoading}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg border border-primary/40 text-sm text-primary hover:bg-primary/10 disabled:opacity-60"
        >
          {storageLoading && <Spinner size="sm" />}
          {storageLoading ? 'Finding folders…' : 'Show storage locations'}
        </button>
      </div>
      {storage && (
        <div className="mt-4 space-y-3 rounded-lg border border-border bg-muted/30 p-3">
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span className="rounded-full border border-border px-2 py-0.5 font-medium text-foreground">
              {storage.mode === 'exe' ? 'Standalone .exe' : 'Source checkout'}
            </span>
            <span>
              {storage.mode === 'exe'
                ? 'Built-in benchmarks are compiled into the executable and quick-test datasets are unpacked on each launch. Use the folders below for your own files.'
                : 'Running from the repository — benchmark definitions and datasets are plain files on disk.'}
            </span>
          </div>
          <ul className="divide-y divide-border">
            {storage.locations.map(loc => (
              <li key={loc.key} className="flex flex-wrap items-start gap-x-2 gap-y-1 py-2">
                <div className="min-w-0 flex-1">
                  <div className="text-xs font-medium text-foreground">{loc.label}</div>
                  <div className="break-all font-mono text-[11px] text-muted-foreground">
                    {loc.path ?? <span className="italic">Not a loose folder on disk</span>}
                  </div>
                  {loc.note && <div className="text-[11px] text-muted-foreground">{loc.note}</div>}
                  {loc.file_count != null && (
                    <div className="text-[11px] text-muted-foreground">{loc.file_count} JSON file{loc.file_count === 1 ? '' : 's'}</div>
                  )}
                </div>
                {loc.path && <CopyButton value={loc.path} />}
                {loc.kind === 'dir' && loc.exists && (
                  <button
                    onClick={() => openStorage(loc)}
                    disabled={storageOpening === loc.key}
                    aria-label={`Open ${loc.label} folder`}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded border border-border text-[11px] hover:bg-muted disabled:opacity-60"
                  >
                    {storageOpening === loc.key && <Spinner size="xs" />}
                    {storageOpening === loc.key ? 'Opening…' : 'Open folder'}
                  </button>
                )}
              </li>
            ))}
          </ul>
          <details className="text-xs text-muted-foreground">
            <summary className="cursor-pointer hover:text-foreground">All folders searched for datasets</summary>
            <ul className="mt-2 space-y-1 font-mono text-[11px]">
              {storage.dataset_dirs.map((dir, i) => <li key={`${dir}-${i}`}>{dir}</li>)}
            </ul>
          </details>
        </div>
      )}
    </Section>
  )
}

export function DataMaintenanceSection() {
  return (
    <Section id="data-maintenance" title="Data maintenance" desc="Review what is stored on disk and run conservative cleanup jobs. Every destructive action shows a preview first." wide hint="Cleanup never touches benchmark datasets, run history or the live database rows. Loading the overview is read-only.">
      <DataMaintenancePanel />
    </Section>
  )
}
