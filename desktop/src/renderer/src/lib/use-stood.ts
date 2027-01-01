import { useCallback, useEffect, useLayoutEffect, useRef } from 'react'
import { HOLD_MS } from '@/lib/answer-press'

/**
 * For a button that stays in its place while it can be pressed again, or while what it
 * answers changes: whether *what* had been as it is for as long as an answer has to stand
 * (lib/answer-press.ts) when the press on it began. A new element in its place would say the
 * same, but the next Tab of the hand that pressed it would lead to it once more.
 */
export function useStood(what: unknown): () => boolean {
  const since = useRef(0)
  useLayoutEffect(() => {
    since.current = performance.now()
  }, [what])

  // When the press that is going on began. A click without one comes from assistive technology.
  const began = useRef<number | null>(null)
  useEffect(() => {
    const down = (e: PointerEvent | KeyboardEvent) => {
      if ('key' in e && (e.repeat || (e.key !== 'Enter' && e.key !== ' '))) return
      began.current = e.timeStamp
    }
    // Its click comes right after.
    const up = () => setTimeout(() => (began.current = null))
    window.addEventListener('pointerdown', down, true)
    window.addEventListener('keydown', down, true)
    window.addEventListener('pointerup', up, true)
    window.addEventListener('keyup', up, true)
    return () => {
      window.removeEventListener('pointerdown', down, true)
      window.removeEventListener('keydown', down, true)
      window.removeEventListener('pointerup', up, true)
      window.removeEventListener('keyup', up, true)
    }
  }, [])
  return useCallback(() => (began.current ?? performance.now()) - since.current >= HOLD_MS, [])
}
