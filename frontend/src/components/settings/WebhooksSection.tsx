import { useRef, useState } from 'react'
import * as api from '@/lib/api'
import { Hint } from '@/components/ui/hint'
import { Spinner } from '@/components/ui/spinner'
import { LoadingState } from '@/components/ui/loading-state'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Section, inputCls, type ToastFn } from './primitives'

// Webhook destinations often carry a secret token in the path — show only
// the origin so the list stays readable without leaking the full URL.
export function maskWebhookUrl(url: string): string {
  try {
    const u = new URL(url)
    const suffix = u.pathname && u.pathname !== '/' ? '/…' : ''
    return `${u.protocol}//${u.host}${suffix}`
  } catch {
    const clean = url.split('?')[0]
    return clean.length > 16 ? `${clean.slice(0, 16)}…` : clean
  }
}

export function WebhooksSection({ toast }: { toast: ToastFn }) {
  // Event subscription registry. Loaded lazily on panel focus/click — never on
  // mount (SettingsTab renders inside a fully mocked API in tests).
  const [webhookEvents, setWebhookEvents] = useState<api.WebhookEventOption[]>([])
  const [webhooks, setWebhooks] = useState<api.WebhookEntry[]>([])
  const [webhooksLoaded, setWebhooksLoaded] = useState(false)
  const [webhooksLoading, setWebhooksLoading] = useState(false)
  const [webhookError, setWebhookError] = useState<string | null>(null)
  const [webhookUrl, setWebhookUrl] = useState('')
  const [newHookEvents, setNewHookEvents] = useState<string[]>(['run.completed'])
  const [editingHook, setEditingHook] = useState<string | null>(null)
  const [editEvents, setEditEvents] = useState<string[]>([])
  const [webhookBusy, setWebhookBusy] = useState(false)
  const [webhookDelete, setWebhookDelete] = useState<api.WebhookEntry | null>(null)
  const webhookLoadingRef = useRef(false)

  const errText = (e: unknown) => e instanceof Error ? e.message : String(e)

  const loadWebhooks = async (force = false): Promise<void> => {
    if (webhookLoadingRef.current && !force) return
    webhookLoadingRef.current = true
    setWebhooksLoading(true)
    setWebhookError(null)
    try {
      const [options, list] = await Promise.all([api.listWebhookEvents(), api.listWebhooks()])
      setWebhookEvents(options.events || [])
      setWebhooks(list.webhooks || [])
      setWebhooksLoaded(true)
    } catch (e) {
      setWebhookError(errText(e))
    } finally {
      webhookLoadingRef.current = false
      setWebhooksLoading(false)
    }
  }

  const ensureWebhooks = () => { if (!webhooksLoaded) void loadWebhooks() }

  const toggleEvent = (id: string, current: string[], setter: (next: string[]) => void) => {
    setter(current.includes(id) ? current.filter(x => x !== id) : [...current, id])
  }

  const addWebhook = async () => {
    const url = webhookUrl.trim()
    if (!url) {
      toast({ title: 'Enter a webhook URL', description: 'A full http(s) endpoint is required.', variant: 'error' })
      return
    }
    setWebhookBusy(true)
    try {
      await api.registerWebhook(url, newHookEvents)
      setWebhookUrl('')
      setNewHookEvents(['run.completed'])
      await loadWebhooks(true)
      toast({ title: 'Webhook added', description: 'Selected run events will be sent to this endpoint.', variant: 'success' })
    } catch (e) {
      toast({ title: 'Could not add webhook', description: errText(e), variant: 'error' })
    } finally {
      setWebhookBusy(false)
    }
  }

  const saveHookEvents = async (id: string) => {
    setWebhookBusy(true)
    try {
      await api.updateWebhookEvents(id, editEvents)
      setEditingHook(null)
      await loadWebhooks(true)
      toast({ title: 'Webhook events updated', variant: 'success' })
    } catch (e) {
      toast({ title: 'Could not update webhook', description: errText(e), variant: 'error' })
    } finally {
      setWebhookBusy(false)
    }
  }

  const deleteHook = async () => {
    if (!webhookDelete) return
    const target = webhookDelete
    setWebhookBusy(true)
    try {
      await api.deleteWebhook(target.id)
      await loadWebhooks(true)
      toast({ title: 'Webhook deleted', description: maskWebhookUrl(target.url), variant: 'success' })
    } catch (e) {
      toast({ title: 'Could not delete webhook', description: errText(e), variant: 'error' })
    } finally {
      setWebhookBusy(false)
      setWebhookDelete(null)
    }
  }

  // Keep events that were registered before their id was added to the catalog.
  const webhookEventOptions: api.WebhookEventOption[] = (() => {
    const byId = new Map<string, string>()
    for (const option of webhookEvents) byId.set(option.id, option.label || option.id)
    for (const hook of webhooks) for (const id of hook.events || []) if (!byId.has(id)) byId.set(id, id)
    if (!byId.has('run.completed')) byId.set('run.completed', 'run.completed')
    return Array.from(byId, ([id, label]) => ({ id, label })).sort((a, b) => a.id.localeCompare(b.id))
  })()

  return (
    <>
      <Section id="webhooks" title="Webhooks" desc="Send run lifecycle events to your own HTTP endpoint. BenchMax POSTs JSON with the event id and run details." wide hint="Webhook URLs are masked in the list. Event types load when you open this panel, not on page load.">
        <div className="space-y-4" onFocusCapture={ensureWebhooks} onClick={ensureWebhooks}>
          <div>
            <span className="text-xs font-medium">Add a webhook</span>
            <div className="mt-1.5 flex flex-wrap gap-2">
              <input value={webhookUrl} onChange={e => setWebhookUrl(e.target.value)}
                placeholder="https://example.com/benchmax-hook"
                className={`${inputCls} max-w-[420px] font-mono`} aria-label="Webhook URL" />
              <button onClick={() => void addWebhook()} disabled={webhookBusy}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)] disabled:opacity-50">
                {webhookBusy && <Spinner size="sm" />}
                {webhookBusy ? 'Adding…' : 'Add webhook'}
              </button>
            </div>
          </div>
          <div>
            <span className="text-xs font-medium">Subscribe to events <Hint text="Pick one or more events. run.completed is selected by default." /></span>
            {webhooksLoaded ? (
              <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1.5">
                {webhookEventOptions.map(option => (
                  <label key={option.id} className="flex items-center gap-1.5 text-[11px]">
                    <input type="checkbox" checked={newHookEvents.includes(option.id)}
                      onChange={() => toggleEvent(option.id, newHookEvents, setNewHookEvents)} />
                    <span className="font-mono">{option.id}</span>
                    {option.label !== option.id && <span className="text-muted-foreground">— {option.label}</span>}
                  </label>
                ))}
              </div>
            ) : webhooksLoading ? (
              <LoadingState label="Loading event types…" className="mt-1.5 text-[11px]" />
            ) : (
              <p className="mt-1.5 text-[11px] text-muted-foreground">Click anywhere in this panel to load event types.</p>
            )}
          </div>
          {webhookError && (
            <div role="alert" className="flex flex-wrap items-center gap-2 rounded-lg border border-red-200 bg-red-50 p-2 text-[11px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-400">
              <span>Could not load webhooks: {webhookError}</span>
              <button onClick={() => void loadWebhooks(true)}
                className="px-2 py-1 rounded border border-current text-[11px] hover:bg-red-100 dark:hover:bg-red-950/50">Retry</button>
            </div>
          )}
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-medium">Registered webhooks</span>
              <button onClick={() => void loadWebhooks(true)} disabled={webhooksLoading}
                className="inline-flex items-center gap-1 px-2 py-1 rounded border border-border text-[11px] hover:bg-muted disabled:opacity-60">
                {webhooksLoading && <Spinner size="xs" />}
                {webhooksLoading ? 'Loading…' : 'Refresh'}
              </button>
            </div>
            {!webhooksLoaded && !webhookError && (
              <p className="mt-2 text-[11px] text-muted-foreground">No webhooks loaded yet. Click this panel or press Refresh.</p>
            )}
            {webhooksLoaded && !webhookError && webhooks.length === 0 && (
              <p className="mt-2 text-[11px] text-muted-foreground">No webhooks registered yet. Add one above to receive run events.</p>
            )}
            {webhooks.length > 0 && (
              <ul className="mt-2 divide-y divide-border rounded-lg border border-border">
                {webhooks.map(hook => (
                  <li key={hook.id} className="px-3 py-2">
                    <div className="flex flex-wrap items-start gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="break-all font-mono text-[11px]">{maskWebhookUrl(hook.url)}</div>
                        <div className="mt-1 flex flex-wrap gap-1">
                          {hook.events && hook.events.length ? hook.events.map(ev => (
                            <span key={ev} className="rounded-full border border-border px-1.5 py-0.5 font-mono text-[10px]">{ev}</span>
                          )) : <span className="text-[10px] text-muted-foreground">No events subscribed</span>}
                        </div>
                      </div>
                      <button onClick={() => { setEditingHook(hook.id); setEditEvents([...(hook.events || [])]) }}
                        className="px-2 py-1 rounded border border-border text-[11px] hover:bg-muted">Edit events</button>
                      <button onClick={() => setWebhookDelete(hook)}
                        className="px-2 py-1 rounded border border-red-200 text-[11px] text-red-600 hover:bg-red-50 dark:border-red-900 dark:text-red-400 dark:hover:bg-red-950/30">Delete</button>
                    </div>
                    {editingHook === hook.id && (
                      <div className="mt-2 rounded-lg border border-border bg-muted/30 p-2">
                        <div className="flex flex-wrap gap-x-4 gap-y-1.5">
                          {webhookEventOptions.map(option => (
                            <label key={option.id} className="flex items-center gap-1.5 text-[11px]">
                              <input type="checkbox" checked={editEvents.includes(option.id)}
                                onChange={() => toggleEvent(option.id, editEvents, setEditEvents)} />
                              <span className="font-mono">{option.id}</span>
                            </label>
                          ))}
                        </div>
                        <div className="mt-2 flex gap-2">
                          <button onClick={() => void saveHookEvents(hook.id)} disabled={webhookBusy}
                            className="inline-flex items-center gap-1 px-3 py-1 rounded-lg bg-primary text-white text-[11px] font-medium disabled:opacity-50">
                            {webhookBusy && <Spinner size="xs" />}
                            Save
                          </button>
                          <button onClick={() => setEditingHook(null)}
                            className="px-3 py-1 rounded border border-border text-[11px] hover:bg-muted">Cancel</button>
                        </div>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </Section>

      <ConfirmDialog
        open={webhookDelete !== null}
        onOpenChange={open => { if (!open) setWebhookDelete(null) }}
        title="Delete webhook?"
        description={webhookDelete ? `${maskWebhookUrl(webhookDelete.url)} will stop receiving run events. This cannot be undone.` : ''}
        onConfirm={() => void deleteHook()}
        confirmText="Delete"
      />
    </>
  )
}
