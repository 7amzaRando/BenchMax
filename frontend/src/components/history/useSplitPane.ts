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

  const commitSplit = (value: number) => {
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
    setSplitPct(Math.min(75, Math.max(25, Math.round(((e.clientX - rect.left) / rect.width) * 100))))
  }
  const endSplitDrag = () => {
    if (!splitDraggingRef.current) return
    splitDraggingRef.current = false
    commitSplit(splitPct)
  }

  return { splitPct, splitRef, commitSplit, onSplitPointerDown, onSplitPointerMove, endSplitDrag }
}

export type SplitPaneController = ReturnType<typeof useSplitPane>
