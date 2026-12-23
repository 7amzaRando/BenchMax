import { memo, useRef, useState } from 'react'
import { useAppDispatch } from '@/lib/context'
import { useDialogFocusTrap } from '@/lib/hooks'

const DISMISS_KEY = 'benchmax-welcome-dismissed'

const STEPS: Array<{ title: string; body: string }> = [
  {
    title: 'Connect your model',
    body: 'Start LM Studio (or any OpenAI-compatible provider), then go to Connection, pick the loaded model and save.',
  },
  {
    title: 'Run a benchmark',
    body: 'Pick a suite on the Run tab - quick test mode uses 5 samples. Press Start and watch live telemetry.',
  },
  {
    title: 'Compare results',
    body: 'History holds per-sample detail, token charts and diffs; Leaderboard ranks your runs side by side.',
  },
]

export default memo(function GettingStarted() {
  const dispatch = useAppDispatch()
  const dialogRef = useRef<HTMLDivElement>(null)
  const [show, setShow] = useState(
    // Storage can be blocked (privacy mode): never crash the app at startup.
    () => { try { return localStorage.getItem(DISMISS_KEY) !== '1' } catch { return true } },
  )

  // Tab stays inside the welcome dialog; backdrop dismissal and focus restore
  // behave exactly as before.
  useDialogFocusTrap(dialogRef, show)

  if (!show) return null
  const dismiss = () => {
    localStorage.setItem(DISMISS_KEY, '1')
    setShow(false)
  }

  return (
    <div className="fixed inset-0 z-[190] flex items-center justify-center bg-black/60 backdrop-blur-sm" onClick={dismiss} role="dialog" aria-modal="true" aria-label="Welcome to BenchMax">
      <div
        ref={dialogRef}
        tabIndex={-1}
        className="bg-card border border-border rounded-xl shadow-2xl max-w-md w-full p-6 space-y-5 animate-fadeInUp outline-none"
        onClick={e => e.stopPropagation()}
      >
        <div>
          <h2 className="text-lg font-bold font-display tracking-tight">Welcome to BenchMax</h2>
          <p className="text-xs text-muted-foreground mt-1">Three steps to your first score.</p>
        </div>
        <ol className="space-y-3">
          {STEPS.map((step, i) => (
            <li key={i} className="flex gap-3">
              <span aria-hidden="true" className="w-6 h-6 rounded-full bg-primary text-white text-[11px] font-bold flex items-center justify-center shrink-0 mt-0.5">{i + 1}</span>
              <span>
                <span className="text-sm font-semibold block leading-snug">{step.title}</span>
                <span className="text-xs text-muted-foreground block mt-0.5 leading-snug">{step.body}</span>
              </span>
            </li>
          ))}
        </ol>
        <div className="flex items-center gap-2 pt-1">
          <button className="px-4 py-2 bg-primary text-white rounded-lg text-xs font-semibold hover:bg-[var(--primary-dark)]" onClick={() => { dismiss(); dispatch({ type: 'SET_ACTIVE_TAB', payload: 'connection' }) }}>
            Go to Connection
          </button>
          <button className="px-4 py-2 rounded-lg text-xs font-medium border border-border bg-muted/40 hover:bg-muted text-muted-foreground" onClick={dismiss}>
            Dismiss
          </button>
        </div>
      </div>
    </div>
  )
})
