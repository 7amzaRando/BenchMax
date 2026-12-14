import type { ReactNode } from 'react'
import { Hint } from '@/components/ui/hint'
import { useToast } from '@/components/ui/toast-provider'
import type { Action } from '@/lib/context'

/** Settings patch payload accepted by the SET_SETTINGS action. */
export type SettingsPatch = Extract<Action, { type: 'SET_SETTINGS' }>['payload']

/** The toast callback from useToast(), passed down so sections don't read context. */
export type ToastFn = ReturnType<typeof useToast>['toast']

export function Section({ id, title, desc, hint, wide, children }: { id: string; title: string; desc: string; hint?: ReactNode; wide?: boolean; children: ReactNode }) {
  return (
    <section id={id} className={`scroll-mt-24 rounded-xl border border-border bg-card p-5 shadow-sm ${wide ? 'xl:col-span-2' : ''}`}>
      <h2 className="text-sm font-semibold tracking-tight">{title}{hint && <Hint text={hint} />}</h2>
      <p className="text-xs text-muted-foreground mt-0.5 mb-4">{desc}</p>
      <div className="space-y-4">{children}</div>
    </section>
  )
}

export function Row({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="block">
      <span className="text-xs font-medium">{label}{hint && <Hint text={hint} />}</span>
      <div className="mt-1.5">{children}</div>
    </label>
  )
}

export const inputCls = 'flex h-9 w-full rounded-lg border border-border bg-card px-3 text-sm focus:outline-none focus:ring-2 focus:ring-[var(--primary)]/40'
