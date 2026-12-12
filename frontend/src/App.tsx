import { useCallback, useState, lazy, Suspense, type ReactNode } from 'react'
import { BenchMaxProvider, useAppDispatch, useAppSelector } from '@/lib/context'
import { useRunPolling, useHealthPolling, useVisibilityPause, useHardwarePolling, useThemeSync, useTitleSync, useKeyboardShortcuts, useSettingsSync } from '@/lib/hooks'
import { APP_VERSION, BENCHMARK_COUNT } from '@/lib/version'
import Sidebar from '@/components/Sidebar'
import TopBar from '@/components/TopBar'
import ShortcutsDialog from '@/components/ShortcutsDialog'
import ServerStatusBanner from '@/components/ServerStatusBanner'
import DockerNoticeDialog from '@/components/DockerNoticeDialog'
import UpdateBanner from '@/components/UpdateBanner'
import RunStatusStrip from '@/components/RunStatusStrip'
import LanLoginGate from '@/components/LanLoginGate'
import CommandPalette from '@/components/CommandPalette'
import GettingStarted from '@/components/GettingStarted'
import Background from '@/components/ui/background'
import { ToastProvider } from '@/components/ui/toast-provider'
import { SkeletonCard, SkeletonTable } from '@/components/Skeleton'
import React from 'react'

class ErrorBoundary extends React.Component<{children: React.ReactNode}, {hasError: boolean}> {
  constructor(props: {children: React.ReactNode}) { super(props); this.state = {hasError: false} }
  static getDerivedStateFromError() { return {hasError: true} }
  componentDidCatch(error: Error) { console.warn('App crash:', error) }
  render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen bg-background text-foreground flex items-center justify-center p-8">
          <div className="text-center space-y-4 max-w-md">
            <h1 className="text-xl font-bold font-display">Something went wrong</h1>
            <p className="text-sm text-muted-foreground">The app hit an unexpected error. Your runs are safe — just refresh.</p>
            <button onClick={() => window.location.reload()} className="px-4 py-2 bg-primary text-white rounded-lg text-sm font-medium hover:bg-[var(--primary-dark)]">Refresh Page</button>
          </div>
        </div>
      )
    }
    return this.props.children
  }
}

class TabErrorBoundary extends React.Component<{children: React.ReactNode; name: string}, {hasError: boolean}> {
  constructor(props: {children: React.ReactNode; name: string}) { super(props); this.state = {hasError: false} }
  static getDerivedStateFromError() { return {hasError: true} }
  componentDidCatch(error: Error) { console.warn(`Tab ${this.props.name} crash:`, error) }
  render() {
    if (this.state.hasError) {
      return (
        <div className="rounded-xl border border-border bg-card p-8 text-center">
          <p className="text-sm font-medium">This tab crashed</p>
          <p className="text-xs text-muted-foreground mt-1">Try again — your data is still there.</p>
          <button onClick={() => this.setState({hasError: false})} className="mt-3 px-3 py-1.5 text-xs bg-muted hover:bg-muted/80 rounded-lg border border-border">Try again</button>
        </div>
      )
    }
    return this.props.children
  }
}

export default function App() {
  return (
    <ToastProvider>
      <ErrorBoundary>
        <BenchMaxProvider>
          <LanLoginGate><AppContent /></LanLoginGate>
        </BenchMaxProvider>
      </ErrorBoundary>
    </ToastProvider>
  )
}

const ConnectionTab = lazy(() => import('@/pages/ConnectionTab'))
const RunBenchmarkTab = lazy(() => import('@/pages/RunBenchmarkTab'))
const HardwareTab = lazy(() => import('@/pages/HardwareTab'))
const HistoryResultsTab = lazy(() => import('@/pages/HistoryResultsTab'))
const LeaderboardTab = lazy(() => import('@/pages/LeaderboardTab'))
const SettingsTab = lazy(() => import('@/pages/SettingsTab'))

function LoadingFallback({ children }: { children: ReactNode }) {
  return (
    <Suspense
      fallback={
        <div className="space-y-5 max-w-[1080px]" aria-busy="true" aria-label="Loading">
          <SkeletonCard />
          <SkeletonCard />
          <SkeletonTable rows={4} />
        </div>
      }
    >
      {children}
    </Suspense>
  )
}

function AppContent() {
  const dispatch = useAppDispatch()
  const activeRunId = useAppSelector(s => s.activeRunId)
  const hasRunProgress = useAppSelector(s => !!(s.activeRunId && s.runStatus?.run_progress))
  const activeTab = useAppSelector(s => s.activeTab)
  const serverOnline = useAppSelector(s => s.serverOnline)
  const [sidebarOpen, setSidebarOpen] = useState(false)

  useRunPolling()
  useHealthPolling()
  useHardwarePolling()
  useThemeSync()
  useTitleSync()
  useKeyboardShortcuts()
  useVisibilityPause()
  useSettingsSync()

  const handleRerun = useCallback((model: string, benchmark: string, params: Record<string, unknown>) => {
    dispatch({ type: 'SET_PENDING_RERUN', payload: { model, benchmark, params } })
    dispatch({ type: 'SET_ACTIVE_TAB', payload: 'run' })
  }, [dispatch])

  return (
    <div className="min-h-screen bg-background text-foreground font-sans">
      <Background />

      <div className="relative z-10 min-h-screen flex">
        <Sidebar open={sidebarOpen} onClose={() => setSidebarOpen(false)} />

        <div className="flex-1 min-w-0 lg:pl-[68px] flex flex-col min-h-screen">
          <TopBar onMenu={() => setSidebarOpen(v => !v)} />

          <main className="flex-1 w-full max-w-[1680px] mx-auto px-4 lg:px-6 py-6 animate-pageIn">
            <UpdateBanner />
            {/* quick status strip when running — pause/resume from any tab */}
            {activeRunId && hasRunProgress && (
              <RunStatusStrip runId={activeRunId} />
            )}

            {activeTab === 'connection' && (
              <TabErrorBoundary name="Connection"><LoadingFallback><ConnectionTab /></LoadingFallback></TabErrorBoundary>
            )}
            {activeTab === 'run' && (
              <TabErrorBoundary name="Run"><LoadingFallback><RunBenchmarkTab /></LoadingFallback></TabErrorBoundary>
            )}
            {activeTab === 'hardware' && (
              <TabErrorBoundary name="Hardware"><LoadingFallback><HardwareTab /></LoadingFallback></TabErrorBoundary>
            )}
            {activeTab === 'history' && (
              <TabErrorBoundary name="History"><LoadingFallback><HistoryResultsTab onRerun={handleRerun} /></LoadingFallback></TabErrorBoundary>
            )}
            {activeTab === 'leaderboard' && (
              <TabErrorBoundary name="Leaderboard"><LoadingFallback><LeaderboardTab onDelete={() => dispatch({ type: 'INCREMENT_HISTORY_REFRESH' })} /></LoadingFallback></TabErrorBoundary>
            )}
            {activeTab === 'settings' && (
              <TabErrorBoundary name="Settings"><LoadingFallback><SettingsTab /></LoadingFallback></TabErrorBoundary>
            )}
          </main>

          <footer className="border-t border-border/40 bg-card/30 backdrop-blur">
            <div className="max-w-[1680px] mx-auto px-4 lg:px-6 py-3 flex flex-wrap items-center gap-2.5 text-[11px] text-muted-foreground">
              <span className="font-mono font-medium tracking-tight">BenchMax <span className="text-foreground">v{APP_VERSION}</span></span>
              <span className="hidden sm:inline-flex items-center gap-2">
                <span className="w-px h-3 bg-border hidden sm:block" />
                <span className="inline-flex items-center gap-1.5 rounded-full border border-border bg-muted/50 px-2.5 py-0.5 font-medium">
                  <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
                  {BENCHMARK_COUNT} benchmarks
                </span>
                <span className="hidden md:inline">Fully local</span>
                <span className="opacity-30 hidden md:inline">·</span>
                <span className="hidden md:inline">Private by design</span>
              </span>
              <span className="ml-auto flex items-center gap-2.5">
                <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium ${serverOnline ? 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/30 dark:text-emerald-300 dark:border-emerald-900' : 'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/30 dark:text-red-300 dark:border-red-900'}`}>
                  <span className={`w-1.5 h-1.5 rounded-full ${serverOnline ? 'bg-emerald-500 animate-pulse' : 'bg-red-500'}`} />
                  {serverOnline ? 'Server online' : 'Server offline'}
                </span>
                <span className="hidden sm:inline-flex items-center gap-1">
                  Press <kbd className="px-1.5 py-0.5 rounded border bg-muted font-mono text-[10px] leading-none">?</kbd>
                  <span className="opacity-60">or</span>
                  <kbd className="px-1.5 py-0.5 rounded border bg-muted font-mono text-[10px] leading-none">Ctrl K</kbd>
                  <span className="opacity-60">for commands</span>
                </span>
              </span>
            </div>
          </footer>
        </div>
      </div>

      <ServerStatusBanner />
      <DockerNoticeDialog />
      <ShortcutsDialog />
      <CommandPalette />
      <GettingStarted />
    </div>
  )
}
