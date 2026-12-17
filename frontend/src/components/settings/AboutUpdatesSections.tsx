import * as api from '@/lib/api'
import { APP_VERSION } from '@/lib/version'
import { useAppSelector } from '@/lib/context'
import { Hint } from '@/components/ui/hint'
import { Section, type ToastFn } from './primitives'

export function UpdatesSection({ updateCheckEnabled, onUpdateCheckEnabled, toast }: {
  updateCheckEnabled: boolean
  onUpdateCheckEnabled: (enabled: boolean) => void
  toast: ToastFn
}) {
  return (
    <Section id="updates" title="Updates" desc="BenchMax checks GitHub releases for a newer version. No auto-install — you always choose.">
      <label className="flex items-center gap-2 text-xs">
        <input
          type="checkbox" checked={updateCheckEnabled}
          onChange={e => onUpdateCheckEnabled(e.target.checked)}
        />
        Check for updates automatically (at most once a day)
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <button
          onClick={async () => {
            try {
              const v = await api.getVersion(true)
              try { localStorage.setItem('bm_update_last_check', String(Date.now())) } catch { /* ignore */ }
              toast({
                title: v.update_available ? `v${v.latest} available` : 'Up to date',
                description: v.update_available ? 'See the banner at the top of the page.' : `You are on v${v.current}.`,
                variant: v.update_available ? 'warning' : 'success',
              })
            } catch {
              toast({ title: 'Update check failed', description: 'Could not reach GitHub releases (offline?).', variant: 'error' })
            }
          }}
          className="px-4 py-2 rounded-lg border border-border text-sm hover:bg-muted"
        >
          Check now
        </button>
          <span className="inline-flex items-center text-[11px] text-muted-foreground">Once a day at most<Hint text="Checking contacts api.github.com once a day at most. Turn it off for a fully offline app." /></span>
      </div>
    </Section>
  )
}

export function AboutSection() {
  const benchmarkCount = useAppSelector(s => s.benchmarkCount)
  return (
    <Section id="about" title="About" desc="What this is and where to get help.">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
        <span className="font-mono font-medium text-foreground">BenchMax v{APP_VERSION}</span>
        <span>{benchmarkCount ?? '…'} benchmarks · fully local</span>
        <a href="https://github.com/7amzaRando/BenchMax" target="_blank" rel="noreferrer" className="hover:text-foreground underline-offset-4 hover:underline">GitHub</a>
        <a href="https://7amzarando.github.io/BenchMax/docs/" target="_blank" rel="noreferrer" className="hover:text-foreground underline-offset-4 hover:underline">Docs</a>
        <span>License AGPL-3.0</span>
      </div>
    </Section>
  )
}
