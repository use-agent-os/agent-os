import { use, useLayoutEffect, useRef, type RefObject } from 'react'
import { MotionContext } from './motion-state'

/**
 * Things side by side, each with a `data-id`: when one goes, the others glide along the
 * line to close the gap. When there is more than one line before or after, they would
 * cross each other on the way, so they are simply in their new places. `change`: differs
 * with each change. `steady`: nothing moves.
 */
export function useLine(line: RefObject<HTMLElement | null>, change: string, steady: boolean) {
  const { loaded, reduced } = use(MotionContext)
  const last = useRef<Map<string, number> | null>(null)
  // Before paint: what is new is measured, and starts from where it was seen.
  useLayoutEffect(() => {
    const items = [...line.current!.querySelectorAll<HTMLElement>('[data-id]')]
    const wraps = new Set(items.map((item) => item.offsetTop)).size > 1
    const was = last.current
    last.current = wraps
      ? null
      : new Map(items.map((item) => [item.dataset.id!, item.getBoundingClientRect().left]))
    if (!was || wraps || !loaded || reduced || steady) return
    for (const item of items) {
      const from = was.get(item.dataset.id!)
      const by = from === undefined ? 0 : from - last.current!.get(item.dataset.id!)!
      if (Math.abs(by) >= 1) loaded.glide(item, by)
    }
  }, [line, change, steady, loaded, reduced])
}
