import {
  Fragment,
  use,
  useEffect,
  useInsertionEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { cn } from '@/lib/utils'
import { MotionContext, ReaderContext } from './motion-state'

/** How a part is seen now: a movement starts from there. */
export const seen = (part: HTMLElement) => ({
  width: part.offsetWidth,
  height: part.offsetHeight,
  opacity: +getComputedStyle(part).opacity,
})
export const NOTHING = { width: 0, height: 0, opacity: 0 }

/** A scroll position is rounded to the pixels of the screen, which are not those of CSS. */
const ROUNDING = 1

interface Hold {
  /** While the part moves. `by`: what it just loaded. False: the reader has scrolled. */
  starts(by?: number): boolean
  /** It stands. What it loads later can start it again. */
  rests(): void
  ends(): void
  /** The same, for the next press: with the page in its place, where that one finds it. */
  hands(): void
}

/** The last press holds the page: one hold for what scrolls. */
const latest = new WeakMap<HTMLElement, Hold>()

/**
 * While a part opens, its beginning stays where it was pressed, as far as the page can
 * scroll: one above it may close, and what it loads may come. The browser would keep
 * something else in place, perhaps what is below. It belongs to the press: the first
 * scroll that is not its own ends it for good, however that came about, and from then on
 * the browser keeps what one reads. So does the next press on the same page.
 */
function holds(part: HTMLElement): Hold {
  let content = part
  let page = part.parentElement
  while (page && !/auto|scroll/.test(getComputedStyle(page).overflowY)) {
    content = page
    page = page.parentElement
  }
  if (!page) return { starts: () => true, rests() {}, ends() {}, hands() {} }
  const scroller = page
  // Now, and not when the part before closes: that may come later, and would take from this
  // one what it has set.
  latest.get(scroller)?.hands()
  let over = false
  let moves = false
  let at = part.getBoundingClientRect().top
  // Where it has the page: anything else was scrolled by someone.
  let mine = scroller.scrollTop
  const scrolled = () => {
    const now = scroller.scrollTop
    // At its end a page that gets shorter goes back by itself.
    const shorter = now < mine && now >= scroller.scrollHeight - scroller.clientHeight - ROUNDING
    return Math.abs(now - mine) > ROUNDING && !shorter
  }
  const keep = () => {
    if (scrolled()) return hold.ends()
    const off = part.getBoundingClientRect().top - at
    if (Math.abs(off) >= 0.5) scroller.scrollTop += off
    mine = scroller.scrollTop
  }
  const look = () => {
    if (scrolled()) hold.ends()
  }
  // It gets higher in each frame, or the page does not stay as high: both are told before
  // that frame is painted.
  const watch = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(keep)
  scroller.addEventListener('scroll', look)
  const hold: Hold = {
    starts(by = 0) {
      if (over) return false
      // For what came the browser may have kept what is below it, already.
      if (by && Math.abs(scroller.scrollTop - mine - by) <= ROUNDING) scroller.scrollTop = mine
      else if (scrolled()) hold.ends()
      if (over) return false
      at = part.getBoundingClientRect().top
      mine = scroller.scrollTop
      moves = true
      scroller.style.overflowAnchor = 'none'
      watch?.observe(part)
      watch?.observe(content)
      return true
    },
    rests() {
      // Only what it set itself: another part may hold the page by now.
      if (moves) scroller.style.removeProperty('overflow-anchor')
      moves = false
      watch?.disconnect()
      mine = scroller.scrollTop
    },
    ends() {
      hold.rests()
      over = true
      scroller.removeEventListener('scroll', look)
    },
    hands() {
      // What closes above has gone on since the last frame.
      if (moves) keep()
      hold.ends()
    },
  }
  latest.set(scroller, hold)
  return hold
}

/**
 * A part that opens and closes, whatever its size: down (`y`), or to the side (`x`) in a
 * row. It is drawn with its first opening and stays, so what was open inside is open
 * again; closed, it is out of reach.
 *
 * `was`: how it stood before it was first drawn, when that is not what `open` says.
 * `gone`: it is closed now. `grows`: when its one child gets higher or lower by itself, by
 * what it loads, the fold goes there from where it is, and its beginning stays in place:
 * until the reader scrolls. Then it has its new height at once.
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
  const held = useRef<Hold | null>(null)
  useEffect(() => () => held.current?.ends(), [])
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

  // Opened again on its way out: in reach before a field in it asks for the focus.
  useInsertionEffect(() => {
    if (open && el.current) el.current.inert = false
  }, [open])
  // Before paint: it starts from where it was seen.
  useLayoutEffect(() => {
    const part = el.current
    if (!part || stands.current === open) return
    stands.current = open
    const from = part.hidden || !shown.current ? NOTHING : seen(part)
    shown.current = true
    held.current?.hands()
    held.current = null
    going.current?.cancel()
    going.current = null
    part.hidden = false
    part.inert = !open
    // Now it has its whole size, which says whether the end stays in sight.
    if (open) reader?.opens(part)
    const moves = loaded && !reduced && (open || reader?.closes(part) !== false)
    const arrived = () => {
      going.current = null
      held.current?.rests()
      part.hidden = !open
      if (open) return
      reader?.closed(part)
      end.current?.()
    }
    if (!moves) return arrived()
    going.current = loaded.fold(part, axis, from, open, arrived)
    if (!open || !grows) return
    held.current = holds(part)
    held.current.starts()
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
      going.current = null
      if (!held.current?.starts(was.height - height)) return
      going.current = loaded.fold(part!, 'y', from, true, () => {
        going.current = null
        held.current?.rests()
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
  // Each opening has its own content, also one that comes while the last still closes.
  const [times, setTimes] = useState({ open, count: 0 })
  if (open !== times.open) setTimes({ open, count: times.count + (open ? 1 : 0) })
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
          <div className="flow-root">
            <Fragment key={times.count}>{children}</Fragment>
          </div>
        </Fold>,
      )
    : null
}
