import { useState, useEffect, useRef } from 'react'
import * as api from '@/lib/api'
import { useAppSelector } from '@/lib/context'
import { useToast } from '@/components/ui/toast-provider'
import type { ControlBusy } from './useRunComposer'

interface UseModelQueueOptions {
  setRunMsg: (message: string) => void
  controlBusy: ControlBusy
  setControlBusy: (busy: ControlBusy) => void
}

/**
 * Model-queue visibility and controls. Polling is server-driven so a queue
 * started elsewhere (CLI/MCP) is still shown, even when the composer holds one
 * model; terminal transitions fire the completion toast once per queue id.
 */
export function useModelQueue({ setRunMsg, controlBusy, setControlBusy }: UseModelQueueOptions) {
  const activeTab = useAppSelector(s => s.activeTab)
  const { toast } = useToast()
  const mountedRef = useRef(true)
  // Drop a poll response that lands after a newer tick's response (>3s LAN
  // latency) instead of regressing queueState to a stale snapshot.
  const pollSeqRef = useRef(0)
  const queueNotifiedRef = useRef(false)
  // Which queue id produced the completion toast. A brand-new (non-terminal)
  // queue must be able to notify again; without this, the first completion
  // silences every queue started later in the same session.
  const notifiedQueueIdRef = useRef<string | null>(null)
  const [queueState, setQueueState] = useState<Record<string, unknown> | null>(null)
  const [queueHaltConfirmOpen, setQueueHaltConfirmOpen] = useState(false)
  const [queueSkipConfirmOpen, setQueueSkipConfirmOpen] = useState(false)

  useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false } }, [])

  // Queue polling is server-driven now: a queue started elsewhere (CLI/MCP)
  // must still be visible even if the composer currently holds one model.
  useEffect(() => {
    if (activeTab && activeTab !== 'run') return
    const id = setInterval(async () => {
      if (!mountedRef.current) return
      if (document.hidden) return  // don't burn cycles/LAN traffic on a hidden tab
      const seq = ++pollSeqRef.current
      try {
        const data = await api.getActiveModelQueue()
        if (!mountedRef.current || seq !== pollSeqRef.current) return
        setQueueState(data as Record<string, unknown>)
        const terminal = data.status === 'completed' || data.status === 'failed' || data.status === 'halted'
        // Re-arm on a different queue id once it is actually running. If the
        // first observation is already terminal (we missed its active phase),
        // leave the flag alone so the one completion toast still fires.
        if (data.queue_id && data.queue_id !== notifiedQueueIdRef.current) {
          notifiedQueueIdRef.current = data.queue_id
          if (!terminal) queueNotifiedRef.current = false
        }
        if (terminal && !queueNotifiedRef.current) {
          queueNotifiedRef.current = true
          toast({ title: "Model queue finished", description: `Queue ${data.status}: ${data.current_model_index}/${data.total_models} models`, variant: data.status === 'completed' ? 'success' : 'warning' })
        }
      } catch { /* transient poll failure — keep polling */ }
    }, 3000)
    return () => clearInterval(id)
  }, [toast, activeTab])

  async function handleHaltModelQueue() { setControlBusy('queue-halt'); try { const r = await api.haltModelQueue(); setRunMsg(r.status) } catch { setRunMsg('Halt queue failed') } finally { setControlBusy(null) } }
  async function handleSkipModelQueue() { setControlBusy('queue-skip'); try { const r = await api.skipModelQueue(); setRunMsg(r.status) } catch { setRunMsg('Skip failed') } finally { setControlBusy(null) } }
  async function handleQueuePause(runId: number) { setControlBusy('queue-pause'); try { const r = await api.pauseRun(runId); setRunMsg(r.status) } catch { setRunMsg('Pause failed') } finally { setControlBusy(null) } }
  async function handleQueueResume(runId: number) { setControlBusy('queue-resume'); try { const r = await api.resumeRun(runId, {}); setRunMsg(r.status) } catch { setRunMsg('Resume failed') } finally { setControlBusy(null) } }

  /** A locally started queue is a fresh completion candidate. */
  function markQueueStarted() {
    queueNotifiedRef.current = false
    notifiedQueueIdRef.current = null
  }

  return {
    queueState, markQueueStarted,
    controlBusy,
    handleHaltModelQueue, handleSkipModelQueue, handleQueuePause, handleQueueResume,
    queueHaltConfirmOpen, setQueueHaltConfirmOpen,
    queueSkipConfirmOpen, setQueueSkipConfirmOpen,
  }
}

export type ModelQueueController = ReturnType<typeof useModelQueue>
