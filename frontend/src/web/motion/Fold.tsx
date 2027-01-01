import { use, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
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
 * While a part opens, its beginning stays where it was pressed, as far as the page can
 * scroll: one above it may close, and what it loads may come. The browser would keep
 * something else in place, perhaps what is below. Returns what ends it; a scroll by hand
 * does too.
 */
function holds(part: HTMLElement): () => void {
  let page = part.parentElement
  while (page && !/auto|scroll/.test(getComputedStyle(page).overflowY)) page = page.parentElement
  if (!page || typeof ResizeObserver === 'undefined') return () => {}
  const scroller = page
  const at = part.getBoundingClientRect().top
  scroller.style.overflowAnchor = 'none'
  // It gets higher in each frame, and this is told before that frame is painted.
  const watch = new ResizeObserver(() => {
    const off = part.getBoundingClientRect().top - at
    if (Math.abs(off) >= 0.5) scroller.scrollTop += off
  })
  watch.observe(part)
  const byHand = ['wheel', 'touchmove', 'keydown', 'pointerdown']
  const end = () => {
    watch.disconnect()
    scroller.style.removeProperty('overflow-anchor')
    byHand.forEach((what) => scroller.removeEventListener(what, end))
  }
  byHand.forEach((what) => scroller.addEventListener(what, end, { passive: true }))
  return end
}

/**
 * A part that opens and closes, whatever its size: down (`y`), or to the side (`x`) in a
 * row. It is drawn with its first opening and stays, so what was open inside is open
 * again; closed, it is out of reach.
 *
 * `was`: how it stood before it was first drawn, when that is not what `open` says.
 * `gone`: it is closed now. `grows`: when its one child gets higher or lower by itself, by
 * what it loads, the fold goes there from where it is, and its beginning stays in place.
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
  const held = useRef<(() => void) | null>(null)
  useEffect(() => () => held.current?.(), [])
  const end = useRef(gone)
  useLayoutEffect(() => {
    end.current = gone
  })
  // React writes this once; from then on the effect below has it. Not when it comes open:
  // what is hidden does not take the focus it asks for (`autoFocus`).
  const [hidden] = useState(!was && !open)
  const shown = useRef(was)
  const [drawn, setDrawn] = useState(open || was)
  if (open && !drawn) setDrawn(true)

  // Before paint: it starts from where it was seen.
  useLayoutEffect(() => {
    const part = el.current
    if (!part || stands.current === open) return
    stands.current = open
    const from = part.hidden || !shown.current ? NOTHING : seen(part)
    shown.current = true
    going.current?.cancel()
    going.current = null
    held.current?.()
    part.hidden = false
    part.inert = !open
    // Now it has its whole size, which says whether the end stays in sight.
    if (open) reader?.opens(part)
    const moves = loaded && !reduced && (open || reader?.closes(part) !== false)
    const arrived = () => {
      going.current = null
      held.current?.()
      part.hidden = !open
      if (open) return
      reader?.closed(part)
      end.current?.()
    }
    if (!moves) return arrived()
    going.current = loaded.fold(part, axis, from, open, arrived)
    if (open && grows) held.current = holds(part)
  }, [open, drawn, axis, grows, loaded, reduced, reader])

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
      held.current?.()
      going.current = loaded.fold(part!, 'y', from, true, () => {
        going.current = null
        held.current?.()
      })
      held.current = holds(part!)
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
          {/* As high as the fold: a margin at its end is in it. */}
          <div className="flow-root">{children}</div>
        </Fold>,
      )
    : null
}
