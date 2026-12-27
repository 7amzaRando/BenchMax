import { useRef, useState } from 'react'

const SPLIT_STORAGE_KEY = 'benchmax-history-split'

/** Master–detail split (xl only), persisted so the layout survives reloads. */
export function useSplitPane() {
  const [splitPct, setSplitPct] = useState<number>(() => {
    try {
      const v = Number(localStorage.getItem(SPLIT_STORAGE_KEY))
      return Number.isFinite(v) && v >= 25 && v <= 75 ? v : 45
    } catch {
      return 45  // storage blocked (privacy mode)
    }
  })
  const splitRef = useRef<HTMLDivElement>(null)
  const splitDraggingRef = useRef(false)
  // Ref mirror of splitPct: pointermove only calls setSplitPct, so reading
  // the state variable in endSplitDrag can persist a stale (pre-last-move)
  // value when pointer-up lands in the same frame.
  const splitPctRef = useRef(splitPct)

  const commitSplit = (value: number) => {
    splitPctRef.current = value
    setSplitPct(value)
    try { localStorage.setItem(SPLIT_STORAGE_KEY, String(value)) } catch { /* storage may be unavailable */ }
  }
  const onSplitPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    splitDraggingRef.current = true
    try { e.currentTarget.setPointerCapture(e.pointerId) } catch { /* jsdom / older browsers */ }
    e.preventDefault()
  }
  const onSplitPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!splitDraggingRef.current || !splitRef.current) return
    const rect = splitRef.current.getBoundingClientRect()
    if (!rect.width) return
    const next = Math.min(75, Math.max(25, Math.round(((e.clientX - rect.left) / rect.width) * 100)))
    splitPctRef.current = next
    setSplitPct(next)
  }
  const endSplitDrag = () => {
    if (!splitDraggingRef.current) return
    splitDraggingRef.current = false
    commitSplit(splitPctRef.current)
  }

  return { splitPct, splitRef, commitSplit, onSplitPointerDown, onSplitPointerMove, endSplitDrag }
}

export type SplitPaneController = ReturnType<typeof useSplitPane>
