import { useEffect, useRef } from 'react'
import { overlayDepth } from '@/components/overlay-layer'

const EDGE_PX = 24
const OPEN_DISTANCE_PX = 56

function covered(target: EventTarget | null): boolean {
  if (overlayDepth() > 0) return true
  // The chat's workspace panel is a sheet of its own on a phone.
  return target instanceof Element && target.closest("[data-presentation='sheet']") !== null
}

/**
 * Open the list of sessions on a deliberate rightward swipe that starts at the left
 * edge. A gesture that is more vertical than horizontal (scrolling the
 * transcript) never opens it, nor one over a dialog or a sheet, which covers it.
 */
export function useEdgeSwipe(enabled: boolean, onOpen: () => void): void {
  const start = useRef<{ x: number; y: number } | null>(null)
  useEffect(() => {
    if (!enabled) return
    const onStart = (e: TouchEvent) => {
      const touch = e.touches[0]
      start.current =
        touch && touch.clientX <= EDGE_PX && !covered(e.target)
          ? { x: touch.clientX, y: touch.clientY }
          : null
    }
    const onMove = (e: TouchEvent) => {
      const origin = start.current
      const touch = e.touches[0]
      if (!origin || !touch) return
      const dx = touch.clientX - origin.x
      const dy = Math.abs(touch.clientY - origin.y)
      if (dy > Math.abs(dx)) {
        start.current = null
        return
      }
      if (dx >= OPEN_DISTANCE_PX) {
        start.current = null
        onOpen()
      }
    }
    const onEnd = () => {
      start.current = null
    }
    document.addEventListener('touchstart', onStart, { passive: true })
    document.addEventListener('touchmove', onMove, { passive: true })
    document.addEventListener('touchend', onEnd)
    document.addEventListener('touchcancel', onEnd)
    return () => {
      document.removeEventListener('touchstart', onStart)
      document.removeEventListener('touchmove', onMove)
      document.removeEventListener('touchend', onEnd)
      document.removeEventListener('touchcancel', onEnd)
    }
  }, [enabled, onOpen])
}
