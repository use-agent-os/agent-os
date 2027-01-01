import { useCallback, useEffect, useLayoutEffect, useRef } from 'react'
import { HOLD_MS } from '@/lib/answer-press'
import { watchPresses } from '@/lib/press-began'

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

  const press = useRef<ReturnType<typeof watchPresses> | null>(null)
  useEffect(() => {
    press.current = watchPresses()
    return press.current.stop
  }, [])
  return useCallback(
    () => (press.current?.began() ?? performance.now()) - since.current >= HOLD_MS,
    [],
  )
}
