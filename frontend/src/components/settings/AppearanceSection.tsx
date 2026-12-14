import { THEMES, type ThemeId } from '@/lib/themes'
import { Section } from './primitives'

export function AppearanceSection({ theme, telemetryPausedByDefault, onThemeChange, onTelemetryPausedChange }: {
  theme: ThemeId
  telemetryPausedByDefault: boolean
  onThemeChange: (theme: ThemeId) => void
  onTelemetryPausedChange: (paused: boolean) => void
}) {
  return (
    <Section id="appearance" title="Appearance" desc="Theme applies instantly and is remembered on this browser." wide>
      <div className="grid gap-4 sm:grid-cols-2">
        {(['light', 'dark'] as const).map(family => (
          <div key={family}>
            <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground mb-2">{family === 'light' ? 'Light family' : 'Dark family'}</h3>
            <div className="flex flex-col gap-2">
              {THEMES.filter(t => t.family === family).map(t => {
                const active = theme === t.id
                return (
                  <button
                    key={t.id}
                    onClick={() => onThemeChange(t.id)}
                    aria-pressed={active}
                    className={`flex items-center gap-3 rounded-lg border px-3 py-2.5 text-left transition-colors ${active ? 'border-[var(--ring)] bg-muted/60 ring-2 ring-[var(--ring)]' : 'border-border hover:border-[var(--border-strong)] hover:bg-muted/40'}`}
                  >
                    <span aria-hidden="true" className="flex -space-x-1.5 shrink-0">
                      {t.swatches.map((hex, i) => (
                        <span key={i} className="w-5 h-5 rounded-full border border-black/20 dark:border-white/20" style={{ background: hex }} />
                      ))}
                    </span>
                    <span className="min-w-0">
                      <span className="flex items-center gap-2 text-xs font-semibold leading-tight">
                        {t.name}
                        {active && <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-[var(--primary-soft)] text-[var(--primary)] dark:text-[var(--primary-light)] font-medium">Active</span>}
                      </span>
                      <span className="block text-[11px] text-muted-foreground leading-snug mt-0.5">{t.desc}</span>
                    </span>
                  </button>
                )
              })}
            </div>
          </div>
        ))}
      </div>
      <label className="flex items-center gap-2 text-xs">
        <input
          type="checkbox" checked={telemetryPausedByDefault}
          onChange={e => onTelemetryPausedChange(e.target.checked)}
        />
        Pause hardware telemetry by default
      </label>
    </Section>
  )
}
