import { useAppDispatch, useAppSelector } from '@/lib/context'
import { useToast } from '@/components/ui/toast-provider'
import { type SettingsPatch } from '@/components/settings/primitives'
import { LiveUpdatesSection, ResilienceSection, RunDefaultsSection } from '@/components/settings/RunSections'
import { AppearanceSection } from '@/components/settings/AppearanceSection'
import { ProviderSection } from '@/components/settings/ProviderSection'
import { AccessSecretsSection } from '@/components/settings/AccessSecretsSection'
import { McpSection } from '@/components/settings/McpSection'
import { WebhooksSection } from '@/components/settings/WebhooksSection'
import { AboutSection, UpdatesSection } from '@/components/settings/AboutUpdatesSections'
import { DataMaintenanceSection, DataSection } from '@/components/settings/DataSections'
import { CustomBenchmarksSection } from '@/components/settings/CustomBenchmarksSection'

const SECTIONS: { id: string; label: string }[] = [
  { id: 'run-defaults', label: 'Run defaults' },
  { id: 'resilience', label: 'Connection resilience' },
  { id: 'live-updates', label: 'Live updates' },
  { id: 'appearance', label: 'Appearance' },
  { id: 'provider', label: 'Provider' },
  { id: 'access', label: 'Access & secrets' },
  { id: 'mcp', label: 'AI access (MCP)' },
  { id: 'webhooks', label: 'Webhooks' },
  { id: 'updates', label: 'Updates' },
  { id: 'data', label: 'Data' },
  { id: 'data-maintenance', label: 'Data maintenance' },
  { id: 'custom', label: 'Custom benchmarks' },
  { id: 'about', label: 'About' },
]

export default function SettingsTab() {
  const dispatch = useAppDispatch()
  const { toast } = useToast()
  const s = useAppSelector(state => state.settings)
  const theme = useAppSelector(state => state.theme)
  const set = (p: SettingsPatch) => dispatch({ type: 'SET_SETTINGS', payload: p })

  return (
    <div className="flex gap-6 max-w-[1360px] w-full">
      <aside className="hidden lg:block w-44 shrink-0">
        <nav className="sticky top-[76px] space-y-0.5 py-1" aria-label="Settings sections">
          <div className="text-[10px] font-semibold tracking-widest uppercase text-muted-foreground px-2 pb-1.5">On this page</div>
          {SECTIONS.map(sec => (
            <button
              key={sec.id}
              onClick={() => document.getElementById(sec.id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })}
              className="block w-full text-left text-xs px-2 py-1.5 rounded-md text-muted-foreground hover:text-foreground hover:bg-muted transition-colors"
            >
              {sec.label}
            </button>
          ))}
        </nav>
      </aside>
      <div className="grid gap-5 flex-1 min-w-0 max-w-[1300px] grid-cols-1 xl:grid-cols-2 items-start">
        <RunDefaultsSection settings={s} set={set} />
        <ResilienceSection settings={s} set={set} />
        <LiveUpdatesSection settings={s} set={set} />
        <AppearanceSection
          theme={theme}
          telemetryPausedByDefault={s.telemetryPausedByDefault}
          onThemeChange={id => dispatch({ type: 'SET_THEME', payload: id })}
          onTelemetryPausedChange={paused => set({ telemetryPausedByDefault: paused })}
        />
        <ProviderSection
          providerUrl={s.providerUrl}
          onChange={url => {
            set({ providerUrl: url })
            dispatch({ type: 'SET_CONNECTION', payload: { apiUrl: url } })
          }}
        />
        <AccessSecretsSection toast={toast} />
        <McpSection toast={toast} />
        <WebhooksSection toast={toast} />
        <UpdatesSection
          updateCheckEnabled={s.updateCheckEnabled}
          onUpdateCheckEnabled={enabled => set({ updateCheckEnabled: enabled })}
          toast={toast}
        />
        <DataSection settings={s} dispatch={dispatch} toast={toast} />
        <DataMaintenanceSection />
        <CustomBenchmarksSection toast={toast} />
        <AboutSection />
      </div>
    </div>
  )
}
