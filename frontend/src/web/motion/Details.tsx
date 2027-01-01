import { use, useLayoutEffect, useRef, type ReactNode } from 'react'
import { NOTHING, seen } from './Fold'
import { MotionContext } from './motion-state'

/**
 * What a `<details>` shows, in place of a plain element after its `<summary>`. The browser
 * keeps what it does: whether it is open, the keys, a search that opens it by itself. Only
 * a press on the summary moves it. Closed, it is closed from the start, and its content
 * goes out of sight behind that (`data-leaves`, base.css; a browser that cannot show it
 * then has it gone at once).
 */
export function DetailsBody({ className, children }: { className?: string; children: ReactNode }) {
  const { loaded, reduced } = use(MotionContext)
  const el = useRef<HTMLDivElement>(null)
  const going = useRef<ReturnType<NonNullable<typeof loaded>['fold']> | null>(null)

  useLayoutEffect(() => {
    const part = el.current!
    const details = part.closest('details')!
    const summary = details.querySelector('summary')
    let pressed = false
    const press = () => {
      pressed = true
      // A press that something else has used opens nothing, and must not count later.
      setTimeout(() => (pressed = false))
    }
    const arrived = () => {
      going.current = null
      part.inert = false
      delete details.dataset.leaves
    }
    // Told before the paint, whatever it was that opened or closed it.
    const watch = new MutationObserver(() => {
      const { open } = details
      const moves = pressed && loaded && !reduced
      pressed = false
      // In sight, so that it can be measured.
      if (moves && !open) details.dataset.leaves = ''
      const from = open && !going.current ? NOTHING : seen(part)
      going.current?.cancel()
      if (!moves) return arrived()
      if (open) delete details.dataset.leaves
      part.inert = !open
      going.current = loaded.fold(part, 'y', from, open, arrived)
    })
    watch.observe(details, { attributeFilter: ['open'] })
    summary?.addEventListener('click', press)
    return () => {
      watch.disconnect()
      summary?.removeEventListener('click', press)
    }
  }, [loaded, reduced])
  useLayoutEffect(() => {
    if (reduced) going.current?.complete()
  }, [reduced])

  return (
    // A margin at its edges is its own: it has the same height while it moves and after.
    <div ref={el} className="flow-root">
      <div className={className}>{children}</div>
    </div>
  )
}
