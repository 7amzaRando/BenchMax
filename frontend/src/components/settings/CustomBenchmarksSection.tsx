import { useEffect, useRef, useState } from 'react'
import * as api from '@/lib/api'
import { Hint } from '@/components/ui/hint'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Row, Section, inputCls, type ToastFn } from './primitives'

const CUSTOM_TEMPLATE = `{
  "schema_version": 1,
  "samples": [
    {
      "task_id": "q1",
      "prompt": "Which SQL clause filters rows?\\nA) WHERE\\nB) GROUP BY\\nC) ORDER BY\\nD) JOIN",
      "type": "mcq",
      "answer": "A",
      "valid_letters": ["A", "B", "C", "D"]
    }
  ]
}`

type CustomDlg = {
  mode: 'new' | 'edit'
  slug: string
  name: string
  description: string
  category: string
  json: string
  errors: string[]
  busy: boolean
}

function newCustomDlg(): CustomDlg {
  return { mode: 'new', slug: '', name: '', description: '', category: 'Custom', json: CUSTOM_TEMPLATE, errors: [], busy: false }
}

function buildCustomDoc(d: CustomDlg): Record<string, unknown> {
  if (!d.name.trim()) throw new Error('Name is required.')
  let parsed: unknown
  try {
    parsed = JSON.parse(d.json)
  } catch (e) {
    throw new Error(`JSON is not valid: ${e instanceof Error ? e.message : String(e)}`)
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('JSON must be an object.')
  return { ...(parsed as Record<string, unknown>), name: d.name.trim(), description: d.description, category: d.category }
}

// The server returns 400 with {"detail": {"errors": [...]}} — fetchJson wraps
// it in an Error whose message holds the raw JSON text, so unwrap it here.
function parseValidationErrors(e: unknown): string[] {
  const msg = e instanceof Error ? e.message : String(e)
  const idx = msg.indexOf('{')
  if (idx >= 0) {
    try {
      const parsed = JSON.parse(msg.slice(idx)) as { detail?: { errors?: unknown } }
      const errors = parsed?.detail?.errors
      if (Array.isArray(errors) && errors.length) return errors.map(String)
    } catch { /* fall through to the raw message */ }
  }
  return [msg]
}

export function CustomBenchmarksSection({ toast }: { toast: ToastFn }) {
  const [customs, setCustoms] = useState<api.CustomBenchmarkMeta[]>([])
  const [customDlg, setCustomDlg] = useState<CustomDlg | null>(null)
  const [customDelete, setCustomDelete] = useState<api.CustomBenchmarkMeta | null>(null)
  const customPanelRef = useRef<HTMLDivElement>(null)

  // Keep Tab cycling inside the custom-benchmark dialog and give it dialog semantics.
  const trapDialogTab = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') { e.stopPropagation(); setCustomDlg(null); return }
    if (e.key !== 'Tab') return
    const root = customPanelRef.current
    if (!root) return
    const focusable = Array.from(
      root.querySelectorAll<HTMLElement>('button, [href], input, textarea, select, [tabindex]:not([tabindex="-1"])')
    ).filter(el => !el.hasAttribute('disabled') && el.tabIndex !== -1)
    if (focusable.length === 0) return
    const first = focusable[0]
    const last = focusable[focusable.length - 1]
    const active = document.activeElement
    if (e.shiftKey && active === first) { e.preventDefault(); last.focus() }
    else if (!e.shiftKey && active === last) { e.preventDefault(); first.focus() }
  }

  const loadCustoms = () =>
    api.listCustomBenchmarks().then(r => setCustoms(r.benchmarks || [])).catch(() => setCustoms([]))

  // Load the saved definitions once on mount.
  useEffect(() => { void loadCustoms() }, [])

  const openEditCustom = async (meta: api.CustomBenchmarkMeta) => {
    try {
      const doc = await api.getCustomBenchmark(meta.slug)
      setCustomDlg({
        mode: 'edit', slug: meta.slug,
        name: doc.name || '', description: doc.description || '', category: doc.category || 'Custom',
        json: JSON.stringify(doc, null, 2), errors: [], busy: false,
      })
    } catch (e: unknown) {
      toast({ title: 'Could not load benchmark', description: e instanceof Error ? e.message : String(e), variant: 'error' })
    }
  }

  const validateCustom = async () => {
    if (!customDlg) return
    let doc: Record<string, unknown>
    try {
      doc = buildCustomDoc(customDlg)
    } catch (e: unknown) {
      setCustomDlg({ ...customDlg, errors: [e instanceof Error ? e.message : String(e)], busy: false })
      return
    }
    try {
      const r = await api.validateCustomBenchmark(doc)
      setCustomDlg({ ...customDlg, errors: r.errors || [], busy: false })
      if (r.ok) toast({ title: 'Definition is valid', description: `${r.samples} sample${r.samples === 1 ? '' : 's'} — ready to save.`, variant: 'success' })
    } catch (e: unknown) {
      setCustomDlg({ ...customDlg, errors: parseValidationErrors(e), busy: false })
    }
  }

  const saveCustom = async () => {
    if (!customDlg) return
    let doc: Record<string, unknown>
    try {
      doc = buildCustomDoc(customDlg)
    } catch (e: unknown) {
      setCustomDlg({ ...customDlg, errors: [e instanceof Error ? e.message : String(e)], busy: false })
      return
    }
    setCustomDlg({ ...customDlg, errors: [], busy: true })
    try {
      if (customDlg.mode === 'edit') await api.updateCustomBenchmark(customDlg.slug, doc)
      else await api.createCustomBenchmark(doc)
      api.invalidateBenchmarksCache() // Run tab refetches on next visit
      setCustomDlg(null)
      await loadCustoms()
      toast({ title: 'Custom benchmark saved', description: 'It is now selectable on the Run tab under the Custom category.', variant: 'success' })
    } catch (e: unknown) {
      setCustomDlg({ ...customDlg, errors: parseValidationErrors(e), busy: false })
    }
  }

  const deleteCustom = async () => {
    if (!customDelete) return
    try {
      await api.deleteCustomBenchmark(customDelete.slug)
      api.invalidateBenchmarksCache()
      toast({ title: 'Custom benchmark deleted', description: `${customDelete.name} is no longer on the Run tab. Past runs are kept.`, variant: 'success' })
      await loadCustoms()
    } catch (e: unknown) {
      toast({ title: 'Delete failed', description: e instanceof Error ? e.message : String(e), variant: 'error' })
    }
    setCustomDelete(null)
  }

  return (
    <>
      <Section id="custom" title="Custom benchmarks" desc="Author your own benchmark as JSON — it appears on the Run tab next to the built-ins." wide hint="Custom benchmarks run locally and use the built-in scorers. Allowed question types: mcq, mcq_multi, exact, exact_multi, constraint, free_form.">
        {customs.length > 0 && (
          <ul className="divide-y divide-border rounded-lg border border-border">
            {customs.map(c => (
              <li key={c.slug} className="flex flex-wrap items-center gap-2 px-3 py-2">
                <div className="min-w-0 flex-1">
                  <span className="text-sm font-medium">{c.name}</span>
                  <span className="ml-2 text-[11px] text-muted-foreground">
                    {c.samples} question{c.samples === 1 ? '' : 's'}
                    {c.updated_at ? ` · updated ${new Date(c.updated_at).toLocaleDateString()}` : ''}
                  </span>
                </div>
                <button
                  onClick={() => openEditCustom(c)}
                  className="px-3 py-1.5 rounded-lg border border-border text-xs hover:bg-muted"
                >
                  Edit
                </button>
                <button
                  onClick={() => setCustomDelete(c)}
                  className="px-3 py-1.5 rounded-lg border border-red-200 text-xs text-red-600 hover:bg-red-50 dark:border-red-900 dark:text-red-400 dark:hover:bg-red-950/30"
                >
                  Delete
                </button>
              </li>
            ))}
          </ul>
        )}
        {customs.length === 0 && (
          <p className="text-xs text-muted-foreground">No custom benchmarks yet. Create one below or import a JSON file.</p>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={() => setCustomDlg(newCustomDlg())}
            className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)]"
          >
            New benchmark
          </button>
        </div>
      </Section>

      {customDlg && (
        <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4" onClick={() => setCustomDlg(null)}>
          <div ref={customPanelRef} role="dialog" aria-modal="true" aria-labelledby="custom-benchmark-title" onKeyDown={trapDialogTab} onClick={e => e.stopPropagation()} className="w-full max-w-2xl max-h-[90vh] overflow-auto rounded-xl border border-primary/20 bg-card/95 p-6 shadow-2xl animate-fadeInUp">
            <h3 id="custom-benchmark-title" className="text-lg font-bold text-foreground">
              {customDlg.mode === 'edit' ? 'Edit custom benchmark' : 'New custom benchmark'}
              <Hint text="Runs locally against the selected model; scored with the built-in scorers. No code execution." />
            </h3>
            <div className="mt-4 grid sm:grid-cols-3 gap-4">
              <Row label="Name">
                <input value={customDlg.name} onChange={e => setCustomDlg({ ...customDlg, name: e.target.value })} autoFocus
                  className={inputCls} placeholder="My Company Eval" aria-label="Custom benchmark name" />
              </Row>
              <Row label="Category">
                <input value={customDlg.category} onChange={e => setCustomDlg({ ...customDlg, category: e.target.value })}
                  className={inputCls} placeholder="Custom" aria-label="Custom benchmark category" />
              </Row>
              <Row label="Description">
                <input value={customDlg.description} onChange={e => setCustomDlg({ ...customDlg, description: e.target.value })}
                  className={inputCls} placeholder="Internal product questions" aria-label="Custom benchmark description" />
              </Row>
            </div>
            <Row label="Definition (JSON)" hint="Name, category and description above override the same keys in the JSON.">
              <textarea
                value={customDlg.json}
                onChange={e => setCustomDlg({ ...customDlg, json: e.target.value })}
                rows={14} spellCheck={false}
                className={`${inputCls} h-auto py-2 font-mono text-xs`}
                aria-label="Custom benchmark JSON definition"
              />
            </Row>
            {customDlg.errors.length > 0 && (
              <div className="rounded-lg border border-red-200 bg-red-50 p-3 dark:border-red-900 dark:bg-red-950/30">
                <span className="text-xs font-medium text-red-700 dark:text-red-400">Fix these problems:</span>
                <ul className="list-disc pl-5 mt-1 space-y-1 text-xs text-red-700 dark:text-red-400">
                  {customDlg.errors.map((err, i) => <li key={i}>{err}</li>)}
                </ul>
              </div>
            )}
            <div className="mt-4 flex flex-wrap items-center gap-2">
              <button onClick={validateCustom} className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted">
                Validate
              </button>
              <button
                onClick={saveCustom} disabled={customDlg.busy}
                className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)] disabled:opacity-50"
              >
                {customDlg.busy ? 'Saving…' : 'Save'}
              </button>
              <button onClick={() => setCustomDlg(null)} className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted">
                Cancel
              </button>
              <label className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted cursor-pointer">
                Import JSON file
                <input
                  type="file" accept=".json,application/json" className="hidden"
                  aria-label="Import benchmark JSON file"
                  onChange={e => {
                    const f = e.target.files?.[0]
                    e.target.value = ''
                    if (!f) return
                    f.text()
                      .then(text => setCustomDlg(d => (d ? { ...d, json: text } : d)))
                      .catch(() => toast({ title: 'Import failed', description: `Could not read ${f.name}.`, variant: 'error' }))
                  }}
                />
              </label>
            </div>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={customDelete !== null}
        onOpenChange={open => { if (!open) setCustomDelete(null) }}
        title="Delete custom benchmark?"
        description={customDelete ? `${customDelete.name} (${customDelete.samples} questions) will be removed from the Run tab. Past run results stay in your history.` : ''}
        onConfirm={deleteCustom}
        confirmText="Delete"
      />
    </>
  )
}
