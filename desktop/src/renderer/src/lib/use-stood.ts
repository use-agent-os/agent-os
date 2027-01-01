import { useCallback, useLayoutEffect, useRef } from 'react'
import { HOLD_MS } from '@/lib/answer-press'

/**
 * For a button that stays in its place while it can be pressed again, or while what it
 * answers changes: whether *what* has been as it is for as long as an answer has to stand
 * (lib/answer-press.ts). A new element in its place would say the same, but the next Tab of
 * the hand that pressed it would lead to it once more.
 */
export function useStood(what: unknown): () => boolean {
  const since = useRef(0)
  useLayoutEffect(() => {
    since.current = performance.now()
  }, [what])
  return useCallback(() => performance.now() - since.current >= HOLD_MS, [])
}
