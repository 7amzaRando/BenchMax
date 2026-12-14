import { useEffect, useState } from 'react'
import * as api from '@/lib/api'
import { Hint } from '@/components/ui/hint'
import { Section, inputCls, type ToastFn } from './primitives'

export function AccessSecretsSection({ toast }: { toast: ToastFn }) {
  const [lanSet, setLanSet] = useState<boolean | null>(null)
  const [lanEnabled, setLanEnabled] = useState<boolean | null>(null)
  const [newPw, setNewPw] = useState('')
  const [newPw2, setNewPw2] = useState('')
  const [hfToken, setHfToken] = useState('')
  const [hfSaved, setHfSaved] = useState(false)
  const [hfError, setHfError] = useState<string | null>(null)

  useEffect(() => {
    api.authStatus().then(r => { setLanSet(r.password_set); setLanEnabled(r.lan_enabled !== false) }).catch(() => { setLanSet(null); setLanEnabled(null) })
    api.getHfToken().then(r => {
      const t = (r as { token?: string }).token || ''
      if (t.includes('*')) { setHfToken(''); setHfSaved(true) }
      else { setHfToken(t); setHfSaved(!!t) }
    }).catch(() => {})
  }, [])

  const savePassword = async () => {
    if (!newPw || newPw !== newPw2) {
      toast({ title: 'Passwords do not match', description: 'Type the same password twice.', variant: 'error' })
      return
    }
    try {
      await api.authSetup(newPw)
      setLanSet(true); setNewPw(''); setNewPw2('')
      toast({ title: 'Password set', description: 'LAN visitors will now see the login screen.', variant: 'success' })
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e)
      toast({ title: 'Could not set password', description: msg.includes('403') ? 'Set the password from the server machine itself, not over the network.' : msg, variant: 'error' })
    }
  }

  const saveHfToken = async () => {
    // A blank submit used to report success even though nothing was stored.
    if (!hfToken.trim()) {
      const msg = 'Enter a HuggingFace token before saving.'
      setHfError(msg)
      toast({ title: 'Token not saved', description: msg, variant: 'warning' })
      return
    }
    setHfError(null)
    try {
      await api.setHfToken(hfToken)
      setHfSaved(!!hfToken)
      toast({ title: 'HuggingFace token saved', variant: 'success' })
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e)
      setHfError(`Could not save token: ${msg}`)
      toast({ title: 'Could not save HuggingFace token', description: msg, variant: 'error' })
    }
  }

  const forgetToken = async () => {
    // Revoke server-side first so a copied token cannot outlive this click;
    // the local copy is removed even when the server is unreachable.
    try { await api.logout() } catch { /* offline: still log out locally */ }
    try { localStorage.removeItem('bm_lan_token') } catch { /* ignore */ }
    toast({ title: 'Logged out of this browser', description: 'This browser will ask for the LAN password again next visit. Other devices keep their pass.', variant: 'success' })
  }

  const toggleLan = async () => {
    if (lanEnabled === null) return
    const next = !lanEnabled
    setLanEnabled(next)
    try {
      const r = await api.setLanAccess(next)
      setLanEnabled(r.enabled)
      toast({
        title: next ? 'LAN access turned on' : 'LAN access turned off',
        description: next
          ? 'Network visitors can reach the login screen (password required).'
          : 'Every network request is refused — existing LAN sessions were logged out too.',
        variant: 'success',
      })
    } catch (e: unknown) {
      setLanEnabled(!next)
      const msg = e instanceof Error ? e.message : String(e)
      toast({ title: 'Could not update LAN access', description: msg.includes('403') ? 'Change this from the server machine itself, not over the network.' : msg, variant: 'error' })
    }
  }

  return (
    <Section id="access" title="Access & secrets" desc="Who can reach this server, and the keys it stores. Provider API keys are never stored — they travel in memory only.">
      <div>
        <div className="flex items-center justify-between gap-4">
          <div className="min-w-0">
            <span className="text-xs font-medium">LAN access<Hint text={<>Instant — no restart. Your own browser on this PC is never affected; turning it off logs out all network visitors. Serving the network at all still needs a start with <code className="font-mono">BENCHMAX_HOST=0.0.0.0</code> (or <code className="font-mono">py cli.py serve --host 0.0.0.0</code>) — without that this switch has no door to guard.</>} /></span>
            <span className="block text-[11px] text-muted-foreground mt-0.5">
              {lanEnabled === null
                ? 'Checking…'
                : lanEnabled
                  ? 'On — devices on your network can reach this server (password required).'
                  : 'Off — every network request is refused, even with a valid password.'}
            </span>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={lanEnabled === true}
            aria-label="LAN access"
            disabled={lanEnabled === null}
            onClick={() => void toggleLan()}
            className={`relative inline-flex h-6 w-11 shrink-0 rounded-full border transition-colors ${lanEnabled ? 'bg-primary border-transparent' : 'bg-muted border-border'} ${lanEnabled === null ? 'opacity-50' : 'cursor-pointer'}`}
          >
            <span className={`absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-transform ${lanEnabled ? 'translate-x-[22px]' : 'translate-x-0.5'}`} />
          </button>
        </div>
      </div>
      <div>
        <span className="text-xs font-medium">LAN password<Hint text={<>Setting works only from the server machine itself. Forgotten password? Stop the server, delete <code className="font-mono">records/.lan_password</code>, restart.</>} /></span>
        <span className="block text-[11px] text-muted-foreground mt-0.5">
          {lanSet === null ? 'Checking…' : lanSet
            ? 'Set — network visitors see a login screen.'
            : lanEnabled === false
              ? 'Not set — LAN access is off, so network visitors are refused anyway.'
              : 'Not set — network visitors can never log in (no password yet). Setting one lets password-holders in.'}
        </span>
        <div className="mt-1.5 flex flex-wrap items-center gap-2">
          <input
            type="password" value={newPw} onChange={e => setNewPw(e.target.value)}
            placeholder="New password" className={`${inputCls} max-w-[220px]`} aria-label="New LAN password"
          />
          <input
            type="password" value={newPw2} onChange={e => setNewPw2(e.target.value)}
            placeholder="Repeat password" className={`${inputCls} max-w-[220px]`} aria-label="Repeat LAN password"
          />
          <button onClick={savePassword} className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)]">
            Set password
          </button>
          <button onClick={forgetToken} title="Delete the saved pass stored in this browser — you'll enter the LAN password again next visit. Other devices keep their pass." className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted">
            Log out of this browser
          </button>
        </div>
      </div>
      <div className="grid sm:grid-cols-2 gap-4">
        <div>
          <span className="text-xs font-medium">HuggingFace token <Hint text="Needed to download gated datasets." />{hfSaved && <span className="ml-1 text-[10px] px-1.5 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 dark:bg-emerald-950/30 dark:text-emerald-300 dark:border-emerald-900">saved</span>}</span>
          <div className="mt-1.5 flex gap-2">
            <input
              type="password" value={hfToken} onChange={e => { setHfToken(e.target.value); if (hfError) setHfError(null) }}
              placeholder={hfSaved ? 'Saved — type to replace' : 'hf_…'} className={inputCls} aria-label="HuggingFace token"
              aria-invalid={!!hfError} aria-describedby={hfError ? 'hf-token-error' : undefined}
            />
            <button
              onClick={() => void saveHfToken()}
              className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)] shrink-0"
            >
              Save
            </button>
          </div>
          {hfError && <p id="hf-token-error" role="alert" className="mt-1 text-[11px] text-red-600 dark:text-red-400">{hfError}</p>}
        </div>
      </div>
    </Section>
  )
}
