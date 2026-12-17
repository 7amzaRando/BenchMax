import { memo } from 'react'
import { useAppDispatch, useAppSelector } from '@/lib/context'
import { Zap, Play, Activity, BarChart3, Trophy, Settings as SettingsIcon } from '@/components/ui/icons'
import { APP_VERSION } from '@/lib/version'

type NavItem = { id: string; label: string; desc: string; icon: React.ReactNode; kbd: string }

// Windows/Linux show Ctrl; only macOS shows the command glyph.
const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || '')
const KBD_MOD = IS_MAC ? '⌘' : 'Ctrl+'

const NAV: NavItem[] = [
  { id: 'connection', label: 'Connection', desc: 'Providers & datasets', icon: <Zap size={18} />, kbd: '1' },
  { id: 'run',        label: 'Run',        desc: 'Benchmarks & queues', icon: <Play size={18} />, kbd: '2' },
  { id: 'hardware',   label: 'Hardware',   desc: 'Live telemetry',      icon: <Activity size={18} />, kbd: '3' },
  { id: 'history',    label: 'History',    desc: 'Results & analysis',  icon: <BarChart3 size={18} />, kbd: '4' },
  { id: 'leaderboard',label: 'Leaderboard',desc: 'Rankings & sync',     icon: <Trophy size={18} />, kbd: '5' },
  { id: 'settings',   label: 'Settings',   desc: 'Defaults & access',   icon: <SettingsIcon size={18} />, kbd: '6' },
]

/* Status badge shown on rail icons: a success tick while connected,
   an amber pulse while a run/queue is live. */
function RailBadge({ kind }: { kind: 'success' | 'run' | null }) {
  if (!kind) return null
  if (kind === 'success') {
    return <span className="absolute -right-0.5 -bottom-0.5 w-2.5 h-2.5 rounded-full border-2 border-[var(--sidebar-bg)]" style={{ background: 'var(--success)' }} aria-hidden="true" />
  }
  return <span className="absolute -right-0.5 -bottom-0.5 w-2.5 h-2.5 rounded-full bg-amber-500 border-2 border-[var(--sidebar-bg)] animate-pulse" aria-hidden="true" />
}


/* Full panel — used by the mobile drawer. */
function PanelContent({ onNavigate }: { onNavigate: () => void }) {
  const dispatch = useAppDispatch()
  const activeTab = useAppSelector(s => s.activeTab)
  const connection = useAppSelector(s => s.connection)
  const isRunning = useAppSelector(s =>
    !!s.runStatus?.run_progress?.status_md?.includes('RUNNING') || s.activeRunId !== null || s.activeBatchId !== null)

  return (
    <>
      {/* connection summary */}
      <div className="px-3 py-3 border-b border-[var(--sidebar-border)]">
        <div className={`flex items-center gap-2.5 rounded-lg border px-3 py-2.5 ${connection.connected ? 'bg-emerald-50/70 dark:bg-emerald-950/20 border-emerald-200/60 dark:border-emerald-900/40' : 'bg-muted/60 border-border'}`}>
          <span
            className="w-2 h-2 rounded-full shrink-0"
            style={connection.connected
              ? { background: 'var(--success)', boxShadow: '0 0 0 4px color-mix(in srgb, var(--success) 18%, transparent)' }
              : { background: 'var(--muted-fg)' }}
          />
          <div className="min-w-0">
            <div className={`text-xs font-semibold leading-none ${connection.connected ? 'text-emerald-700 dark:text-emerald-300' : 'text-muted-foreground'}`}>
              {connection.connected ? 'Connected' : 'Not connected'}
            </div>
            <div className="text-[11px] font-mono text-muted-foreground leading-snug mt-1">
              {connection.connected
                ? (connection.selectedModel || `${connection.models.length} models`)
                : 'Select a provider to begin'}
            </div>
          </div>
          {isRunning && (
            <span className="ml-auto inline-flex items-center gap-1 text-[10px] font-semibold px-1.5 py-1 rounded-full bg-amber-500 text-white animate-pulse">
              RUN
            </span>
          )}
        </div>
        {connection.connected && connection.models.length > 0 && (
          <div className="mt-2 text-[11px] text-muted-foreground font-mono px-1">
            {connection.models.length} model{connection.models.length !== 1 ? 's' : ''} available
          </div>
        )}
      </div>

      {/* nav */}
      <nav className="flex-1 overflow-y-auto p-3 space-y-1" aria-label="App sections">
        <div className="text-[10px] font-semibold tracking-widest text-muted-foreground px-2 pt-1 pb-2 uppercase">Navigate</div>
        {NAV.map(item => {
          const active = activeTab === item.id
          return (
            <button
              key={item.id}
              onClick={() => { dispatch({ type: 'SET_ACTIVE_TAB', payload: item.id }); onNavigate() }}
              aria-current={active ? 'page' : undefined}
              className={[
                "w-full flex items-center gap-3 rounded-lg px-3 py-2 text-left transition-colors border",
                active
                  ? "nav-active border-transparent"
                  : "border-transparent text-muted-foreground hover:text-foreground hover:bg-muted hover:border-border",
              ].join(" ")}
            >
              <span className={`shrink-0 ${active ? 'text-[var(--primary)] dark:text-[var(--primary-light)]' : 'text-muted-foreground'}`}>
                {item.icon}
              </span>
              <span className="min-w-0 flex-1">
                <span className="block text-[13px] leading-none">{item.label}</span>
                <span className={`block text-[11px] leading-none mt-1 ${active ? 'text-[var(--primary)]/70 dark:text-white/70' : 'text-muted-foreground'}`}>{item.desc}</span>
              </span>
              <span className={`hidden xl:inline-flex text-[10px] font-mono px-1.5 py-0.5 rounded border ${active ? 'bg-white/80 dark:bg-white/15 border-transparent' : 'bg-card border-border text-muted-foreground'}`}>
                {KBD_MOD}{item.kbd}
              </span>
            </button>
          )
        })}
      </nav>

      {/* footer */}
      <div className="p-3 border-t border-[var(--sidebar-border)]">
        <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
          <span className="font-mono">AGPL-3.0</span>
          <span className="opacity-40">·</span>
          <a href="https://github.com/7amzaRando/BenchMax" target="_blank" rel="noreferrer" className="hover:text-foreground underline-offset-4 hover:underline">GitHub</a>
          <span className="opacity-40">·</span>
          <a href="https://7amzarando.github.io/BenchMax/docs/" target="_blank" rel="noreferrer" className="hover:text-foreground underline-offset-4 hover:underline">Docs</a>
          <span className="ml-auto font-mono text-[10px] text-muted-foreground/70">Local first</span>
        </div>
      </div>
    </>
  )
}

export default memo(function Sidebar({ open, onClose }: { open: boolean; onClose: () => void }) {
  const dispatch = useAppDispatch()
  const activeTab = useAppSelector(s => s.activeTab)
  const isConnected = useAppSelector(s => s.connection.connected)
  const benchmarkCount = useAppSelector(s => s.benchmarkCount)
  const isRunning = useAppSelector(s =>
    !!s.runStatus?.run_progress?.status_md?.includes('RUNNING') || s.activeRunId !== null || s.activeBatchId !== null)

  return (
    <>
      {/* ── Mobile drawer: the full panel (mounted only when open) ── */}
      {open && <div className="fixed inset-0 z-40 bg-black/30 backdrop-blur-sm lg:hidden" onClick={onClose} aria-hidden="true" />}
      {open && (
        <div
          className="lg:hidden fixed top-0 left-0 z-50 h-dvh w-[272px] border-r flex flex-col bg-[var(--sidebar-bg)] border-[var(--sidebar-border)] animate-fadeInUp"
          role="dialog" aria-label="Navigation" aria-modal="true"
        >
        <div className="h-14 px-5 flex items-center gap-3 border-b border-[var(--sidebar-border)] shrink-0">
          <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-[var(--primary)] to-[var(--secondary)] flex items-center justify-center text-white font-display font-bold text-[13px] tracking-tight shadow-sm">
            BM
          </div>
          <div className="min-w-0 flex-1">
            <div className="font-display font-bold text-[15px] leading-none tracking-tight">BenchMax</div>
            <div className="text-[11px] text-muted-foreground font-mono leading-none mt-1">v{APP_VERSION} · {benchmarkCount ?? '…'} benchmarks</div>
          </div>
          <button onClick={onClose} className="p-1.5 rounded-md hover:bg-muted text-muted-foreground" aria-label="Close navigation">
            <svg width={16} height={16} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75}><path d="M18 6L6 18M6 6l12 12" /></svg>
          </button>
        </div>
        <PanelContent onNavigate={onClose} />
        </div>
      )}

      {/* ── Desktop rail: 68px icon column ── */}
      <aside
        className="hidden lg:flex fixed top-0 left-0 z-50 h-dvh w-[68px] flex-col border-r bg-[var(--sidebar-bg)] border-[var(--sidebar-border)]"
        aria-label="Primary"
      >
        {/* brand mark */}
        <div className="h-12 flex items-center justify-center border-b border-[var(--sidebar-border)] shrink-0">
          <div className="w-9 h-9 rounded-lg bg-gradient-to-br from-[var(--primary)] to-[var(--secondary)] flex items-center justify-center text-white font-display font-bold text-[13px] tracking-tight shadow-sm" title={`BenchMax v${APP_VERSION}`}>
            BM
          </div>
        </div>

        {/* icon nav */}
        <nav className="flex-1 py-3 flex flex-col items-center gap-1" aria-label="App sections">
          {NAV.map(item => {
            const active = activeTab === item.id
            const badge = item.id === 'connection' ? (isConnected ? 'success' : null) : item.id === 'run' ? (isRunning ? 'run' : null) : null
            return (
              <button
                key={item.id}
                onClick={() => dispatch({ type: 'SET_ACTIVE_TAB', payload: item.id })}
                aria-current={active ? 'page' : undefined}
                aria-label={item.label}
                title={`${item.label} · ${KBD_MOD}${item.kbd}`}
                className={[
                  "group relative w-11 h-11 flex items-center justify-center rounded-xl transition-colors border outline-none",
                  active
                    ? "nav-active border-transparent"
                    : "border-transparent text-muted-foreground hover:text-foreground hover:bg-muted focus-visible:ring-2 focus-visible:ring-[var(--ring)]",
                ].join(" ")}
              >
                <span className="relative flex items-center justify-center">
                  {item.icon}
                  <RailBadge kind={badge} />
                </span>              </button>
            )
          })}
        </nav>

        {/* footer: short version + links as icons */}
        <div className="border-t border-[var(--sidebar-border)] py-2 flex flex-col items-center gap-1">
          <a
            href="https://github.com/7amzaRando/BenchMax" target="_blank" rel="noreferrer"
            aria-label="GitHub repository"
            title="GitHub"
            className="group relative w-11 h-11 flex items-center justify-center rounded-xl text-muted-foreground hover:text-foreground hover:bg-muted transition-colors outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
          >
            <svg width={18} height={18} viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 .5C5.65.5.5 5.65.5 12c0 5.08 3.29 9.39 7.86 10.91.58.11.79-.25.79-.56 0-.27-.01-1.17-.02-2.12-3.2.7-3.87-1.36-3.87-1.36-.52-1.33-1.28-1.68-1.28-1.68-1.04-.71.08-.7.08-.7 1.15.08 1.76 1.18 1.76 1.18 1.03 1.76 2.7 1.25 3.36.96.1-.75.4-1.25.72-1.54-2.55-.29-5.24-1.28-5.24-5.69 0-1.26.45-2.28 1.18-3.09-.12-.29-.51-1.46.11-3.03 0 0 .97-.31 3.17 1.18a11.1 11.1 0 0 1 5.76 0c2.2-1.5 3.17-1.18 3.17-1.18.62 1.57.23 2.74.11 3.03.73.81 1.18 1.83 1.18 3.09 0 4.42-2.7 5.39-5.27 5.67.41.35.78 1.05.78 2.12 0 1.53-.02 2.76-.02 3.14 0 .3.2.67.8.56A10.94 10.94 0 0 0 23.5 12C23.5 5.65 18.35.5 12 .5z"/></svg>          </a>
          <a
            href="https://7amzarando.github.io/BenchMax/docs/" target="_blank" rel="noreferrer"
            aria-label="Documentation"
            title="Docs"
            className="group relative w-11 h-11 flex items-center justify-center rounded-xl text-muted-foreground hover:text-foreground hover:bg-muted transition-colors outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
          >
            <svg width={18} height={18} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M4 4a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v18l-4-3-4 3-4-3-4 3V4z" /></svg>          </a>
          <span className="text-[9px] font-mono text-muted-foreground/80 px-1 text-center leading-tight select-none" aria-hidden="true">v{APP_VERSION}</span>
        </div>
      </aside>
    </>
  )
})