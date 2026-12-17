import { useCallback, useEffect, useState, lazy, Suspense, type ReactNode } from 'react'
import { BenchMaxProvider, useAppDispatch, useAppSelector } from '@/lib/context'
import { useRunPolling, useHealthPolling, useVisibilityPause, useHardwarePolling, useThemeSync, useTitleSync, useKeyboardShortcuts, useSettingsSync } from '@/lib/hooks'
import { APP_VERSION } from '@/lib/version'
import * as api from '@/lib/api'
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
import { SkeletonCard, SkeletonTable, SkeletonStatRow, SkeletonChart, SkeletonForm } from '@/components/Skeleton'
import { TopProgress } from '@/components/ui/top-progress'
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

/**
 * A lazy chunk that no longer exists (the app was rebuilt while this tab was
 * open) can never recover from re-rendering: the module is gone until reload.
 * Detect that class of error so the card offers Reload instead of a futile
 * "Try again" (JOURNAL 2026-12-11: stale index.html -> hash-deleted chunk).
 */
function isChunkLoadError(error: unknown): boolean {
  const err = error as { name?: string; message?: string } | null
  const msg = String(err?.message || '')
  return err?.name === 'ChunkLoadError'
    || /Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module|Loading chunk [\w-]+ failed/i.test(msg)
}

export class TabErrorBoundary extends React.Component<{children: React.ReactNode; name: string}, {hasError: boolean; chunkError: boolean}> {
  constructor(props: {children: React.ReactNode; name: string}) { super(props); this.state = {hasError: false, chunkError: false} }
  static getDerivedStateFromError(error: unknown) { return {hasError: true, chunkError: isChunkLoadError(error)} }
  componentDidCatch(error: Error) { console.warn(`Tab ${this.props.name} crash:`, error) }
  render() {
    if (this.state.hasError) {
      if (this.state.chunkError) {
        return (
          <div className="rounded-xl border border-border bg-card p-8 text-center">
            <p className="text-sm font-medium">This tab failed to load</p>
            <p className="text-xs text-muted-foreground mt-1">BenchMax was updated while this tab was open, so part of the app is out of date. Reload to get the latest version.</p>
            <button onClick={() => window.location.reload()} className="mt-3 px-3 py-1.5 text-xs bg-primary text-white rounded-lg hover:bg-[var(--primary-dark)]">Reload page</button>
          </div>
        )
      }
      return (
        <div className="rounded-xl border border-border bg-card p-8 text-center">
          <p className="text-sm font-medium">This tab crashed</p>
          <p className="text-xs text-muted-foreground mt-1">Try again — your data is still there.</p>
          <div className="mt-3 flex items-center justify-center gap-2">
            <button onClick={() => this.setState({hasError: false, chunkError: false})} className="px-3 py-1.5 text-xs bg-muted hover:bg-muted/80 rounded-lg border border-border">Try again</button>
            <button onClick={() => window.location.reload()} className="px-3 py-1.5 text-xs text-muted-foreground hover:text-foreground rounded-lg">Reload page</button>
          </div>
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

type TabSkeletonVariant = 'connection' | 'run' | 'hardware' | 'history' | 'leaderboard' | 'settings'

/** Tab-shaped skeleton so a lazy chunk load previews the layout it replaces. */
export function TabSkeleton({ variant = 'history' }: { variant?: TabSkeletonVariant }) {
  return (
    <div className="space-y-5 max-w-[1080px]" aria-busy="true" aria-label="Loading">
      <TopProgress />
      {variant === 'connection' && (
        <>
          <SkeletonCard />
          <div className="grid gap-5 lg:grid-cols-2"><SkeletonCard /><SkeletonCard /></div>
          <SkeletonTable rows={4} />
        </>
      )}
      {variant === 'run' && (
        <>
          <SkeletonCard />
          <div className="grid gap-5 lg:grid-cols-2"><SkeletonCard /><SkeletonForm /></div>
        </>
      )}
      {variant === 'hardware' && (
        <>
          <SkeletonStatRow />
          <div className="grid gap-5 lg:grid-cols-2"><SkeletonChart /><SkeletonChart /></div>
        </>
      )}
      {variant === 'history' && (
        <>
          <SkeletonStatRow tiles={4} />
          <SkeletonCard />
          <SkeletonTable rows={6} />
        </>
      )}
      {variant === 'leaderboard' && (
        <>
          <SkeletonStatRow tiles={3} />
          <SkeletonTable rows={6} />
        </>
      )}
      {variant === 'settings' && (
        <>
          <SkeletonCard />
          <SkeletonForm fields={3} />
          <SkeletonTable rows={3} />
        </>
      )}
    </div>
  )
}

function LoadingFallback({ variant, children }: { variant?: TabSkeletonVariant; children: ReactNode }) {
  return <Suspense fallback={<TabSkeleton variant={variant} />}>{children}</Suspense>
}

function AppContent() {
  const dispatch = useAppDispatch()
  const activeRunId = useAppSelector(s => s.activeRunId)
  const hasRunProgress = useAppSelector(s => !!(s.activeRunId && s.runStatus?.run_progress))
  const activeTab = useAppSelector(s => s.activeTab)
  const serverOnline = useAppSelector(s => s.serverOnline)
  const benchmarkCount = useAppSelector(s => s.benchmarkCount)
  const [sidebarOpen, setSidebarOpen] = useState(false)

  // Load the benchmark catalog once for the count badges across the shell.
  // The api module caches the response, so the Run tab's own fetch is shared.
  useEffect(() => {
    let mounted = true
    api.getBenchmarks()
      .then(d => {
        if (mounted) dispatch({ type: 'SET_BENCHMARK_COUNT', payload: (d.benchmarks || []).length })
      })
      .catch(() => { /* catalog unavailable — badges keep the placeholder */ })
    return () => { mounted = false }
  }, [dispatch])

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
              <TabErrorBoundary name="Connection"><LoadingFallback variant="connection"><ConnectionTab /></LoadingFallback></TabErrorBoundary>
            )}
            {activeTab === 'run' && (
              <TabErrorBoundary name="Run"><LoadingFallback variant="run"><RunBenchmarkTab /></LoadingFallback></TabErrorBoundary>
            )}
            {activeTab === 'hardware' && (
              <TabErrorBoundary name="Hardware"><LoadingFallback variant="hardware"><HardwareTab /></LoadingFallback></TabErrorBoundary>
            )}
            {activeTab === 'history' && (
              <TabErrorBoundary name="History"><LoadingFallback variant="history"><HistoryResultsTab onRerun={handleRerun} /></LoadingFallback></TabErrorBoundary>
            )}
            {activeTab === 'leaderboard' && (
              <TabErrorBoundary name="Leaderboard"><LoadingFallback variant="leaderboard"><LeaderboardTab onDelete={() => dispatch({ type: 'INCREMENT_HISTORY_REFRESH' })} /></LoadingFallback></TabErrorBoundary>
            )}
            {activeTab === 'settings' && (
              <TabErrorBoundary name="Settings"><LoadingFallback variant="settings"><SettingsTab /></LoadingFallback></TabErrorBoundary>
            )}
          </main>

          <footer className="border-t border-border/40 bg-card/30 backdrop-blur">
            <div className="max-w-[1680px] mx-auto px-4 lg:px-6 py-3 flex flex-wrap items-center gap-2.5 text-[11px] text-muted-foreground">
              <span className="font-mono font-medium tracking-tight">BenchMax <span className="text-foreground">v{APP_VERSION}</span></span>
              <span className="hidden sm:inline-flex items-center gap-2">
                <span className="w-px h-3 bg-border hidden sm:block" />
                <span className="inline-flex items-center gap-1.5 rounded-full border border-border bg-muted/50 px-2.5 py-0.5 font-medium">
                  <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
                  {benchmarkCount ?? '…'} benchmarks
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
