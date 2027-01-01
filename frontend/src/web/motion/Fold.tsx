import { use, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { cn } from '@/lib/utils'
import { MotionContext, ReaderContext } from './motion-state'

/** How a part is seen now: a movement starts from there. */
export const seen = (part: HTMLElement) => ({
  width: part.offsetWidth,
  height: part.offsetHeight,
  opacity: +getComputedStyle(part).opacity,
})
export const NOTHING = { width: 0, height: 0, opacity: 0 }

/**
 * A part that opens and closes, whatever its size: down (`y`), or to the side (`x`) in a
 * row. It is drawn with its first opening and stays, so what was open inside is open
 * again; closed, it is out of reach.
 *
 * `was`: how it stood before it was first drawn, when that is not what `open` says.
 * `gone`: it is closed now. `grows`: when its one child gets higher or lower by itself, by
 * what it loads, the fold goes there from where it is.
 */
export function Fold({
  open,
  was = open,
  axis = 'y',
  gone,
  grows = false,
  className,
  children,
}: {
  open: boolean
  was?: boolean
  axis?: 'x' | 'y'
  gone?: () => void
  grows?: boolean
  className?: string
  children: ReactNode
}) {
  const { loaded, reduced } = use(MotionContext)
  const reader = use(ReaderContext)
  const el = useRef<HTMLDivElement>(null)
  const stands = useRef(was)
  const going = useRef<ReturnType<NonNullable<typeof loaded>['fold']> | null>(null)
  const end = useRef(gone)
  useLayoutEffect(() => {
    end.current = gone
  })
  // React writes this once; from then on the effect below has it.
  const [hidden] = useState(!was)
  const [drawn, setDrawn] = useState(open || was)
  if (open && !drawn) setDrawn(true)

  // Before paint: it starts from where it was seen.
  useLayoutEffect(() => {
    const part = el.current
    if (!part || stands.current === open) return
    stands.current = open
    const from = part.hidden ? NOTHING : seen(part)
    going.current?.cancel()
    going.current = null
    part.hidden = false
    part.inert = !open
    // Now it has its whole size, which says whether the end stays in sight.
    if (open) reader?.opens(part)
    const moves = loaded && !reduced && (open || reader?.closes(part) !== false)
    const arrived = () => {
      going.current = null
      part.hidden = !open
      if (open) return
      reader?.closed(part)
      end.current?.()
    }
    if (moves) going.current = loaded.fold(part, axis, from, open, arrived)
    else arrived()
  }, [open, drawn, axis, loaded, reduced, reader])

  useLayoutEffect(() => {
    if (reduced) going.current?.complete()
  }, [reduced])

  useLayoutEffect(() => {
    const part = el.current
    const inner = part?.firstElementChild as HTMLElement | null | undefined
    if (!grows || !inner || !loaded || reduced || typeof ResizeObserver === 'undefined') return
    let was = { width: inner.offsetWidth, height: inner.offsetHeight }
    // Told before the paint: the new height is not seen at once.
    const watch = new ResizeObserver(() => {
      const { width, height } = was
      was = { width: inner.offsetWidth, height: inner.offsetHeight }
      // Text that wraps in a narrower window is no news, and what closes goes on closing.
      if (!stands.current || was.height === height || was.width !== width) return
      // On its way already, it goes on from where it is. Else it had the old height.
      const from = { ...seen(part!), ...(going.current ? {} : { height }) }
      going.current?.cancel()
      going.current = loaded.fold(part!, 'y', from, true, () => {
        going.current = null
      })
    })
    watch.observe(inner)
    return () => watch.disconnect()
  }, [grows, drawn, loaded, reduced])

  return drawn ? (
    <div ref={el} hidden={hidden} data-fold={axis} className={className}>
      {children}
    </div>
  ) : null
}

/**
 * A fold for what is there only while it is open: what is in it begins anew each time.
 * What it loads once it is open makes its room at the same pace. `around`: what it stands
 * in, and goes with it (a row of a table). In a column with a gap it takes that back
 * (`className="-mt-2"`) and has it inside, or the column jumps by it.
 */
export function Unfold({
  open,
  className,
  around = (fold) => fold,
  children,
}: {
  open: boolean
  className?: string
  around?: (fold: ReactNode) => ReactNode
  children: ReactNode
}) {
  const [drawn, setDrawn] = useState(open)
  // Open from the start, it is simply there.
  const [was, setWas] = useState(open)
  if (open && !drawn) {
    setDrawn(true)
    setWas(false)
  }
  return drawn
    ? around(
        <Fold
          open={open}
          was={was}
          gone={() => setDrawn(false)}
          grows
          className={cn('flow-root', className)}
        >
          <div>{children}</div>
        </Fold>,
      )
    : null
}
