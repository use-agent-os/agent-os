import type { HTMLMotionProps } from 'motion/react'
import * as m from 'motion/react-m'
import {
  createContext,
  isValidElement,
  use,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactElement,
  type ReactNode,
} from 'react'
import { Motion } from './Motion'
import { MotionContext, useFrom } from './motion-state'
import { FEW_ROWS, GLIDE, WAYS } from './presets'

interface Shown {
  key: string
  child: ReactElement
  /** It is gone from the list and still closes its box. */
  leaving: boolean
}

interface InList {
  /** Goes up when rows changed places. */
  order: number
  /** It is one of those that passed the others. */
  passed: boolean
  /** The last change is not shown as one: a filter was typed, or half of the list went. */
  still: boolean
  leaving: boolean
  gone(): void
}
const RowContext = createContext<InList | null>(null)

/**
 * What changed between two drawings of a list: how many rows came and went, and which
 * passed the others, up or down, whichever are fewer. The others keep their order.
 */
export function compare(before: readonly string[], after: readonly string[]) {
  const was = new Map(before.map((key, i) => [key, i]))
  const stays = after.filter((key) => was.has(key))
  const at = stays.map((key) => was.get(key)!)
  const count = before.length + after.length - 2 * stays.length
  if (at.every((place, i) => i === 0 || place > at[i - 1]!)) return { passed: [], count }
  const up = stays.filter((_, i) => at.slice(i).some((place) => place < at[i]!))
  const down = stays.filter((_, i) => at.slice(0, i).some((place) => place > at[i]!))
  return { passed: down.length < up.length ? down : up, count }
}

/**
 * The rows with the leaving ones kept beside the neighbour they had: never on the other
 * side of a row that came in the meantime.
 */
export function withLeaving(before: readonly Shown[], rows: readonly Shown[]): Shown[] {
  const shown = [...rows]
  const at = (key: string | undefined) => shown.findIndex((row) => row.key === key)
  before.forEach((row, i) => {
    if (at(row.key) >= 0) return
    const above = at(before[i - 1]?.key)
    const below = before.slice(i + 1).find((next) => at(next.key) >= 0)
    const place = above >= 0 ? above + 1 : below ? at(below.key) : 0
    shown.splice(place, 0, { ...row, leaving: true })
  })
  return shown
}

const rowsOf = (children: ReactNode): Shown[] =>
  [children]
    .flat(2)
    .flatMap((child) =>
      isValidElement(child) && child.key !== null ? { key: child.key, child, leaving: false } : [],
    )
const keysOf = (rows: readonly Shown[]) => rows.map((row) => row.key)

/**
 * The rows of a list that comes and goes: a row that is gone leaves and the ones below
 * close the gap, a new one makes its room. One that passes others does not cross them:
 * they make room, and it fades in there. The first rows are simply there.
 * `quiet`: when this changes, the change is not shown (the text of a filter).
 *
 * Not the library's AnimatePresence: it puts a leaving row back by its number, so one
 * that comes above it at the same moment sends it across its neighbour.
 */
export function Rows({ quiet = null, children }: { quiet?: string | null; children: ReactNode }) {
  const moves = useFrom('away') !== false
  const [last, setLast] = useState(() => {
    const rows = rowsOf(children)
    return { children, quiet, rows, shown: rows, order: 0, passed: [] as string[], still: true }
  })
  // At every drawing, not only when a row goes: what leaves is what was last seen.
  if (last.children !== children || last.quiet !== quiet) {
    const rows = rowsOf(children)
    const { passed, count } = compare(keysOf(last.rows), keysOf(rows))
    const quick = !moves || last.quiet !== quiet || Math.max(count, passed.length) > FEW_ROWS
    const kept = quick ? rows : withLeaving(last.shown, rows)
    // Rows come or go while others change places: on two ways at once they would run
    // into each other. Then all of it is simply as it is now.
    const both = passed.length > 0 && (count > 0 || kept.some((row) => row.leaving))
    const still = quick || both
    const glide = passed.length > 0 && !still
    setLast({
      ...{ children, quiet, rows, still, shown: both ? rows : kept },
      ...(glide ? { passed, order: last.order + 1 } : { passed: [], order: last.order }),
    })
  }
  // Nothing moves any more: what was leaving is gone.
  else if (!moves && last.shown !== last.rows) setLast({ ...last, shown: last.rows, still: true })
  const { order, passed, still } = last
  const gone = (key: string) =>
    setLast((now) => ({
      ...now,
      shown: now.shown.filter((row) => !row.leaving || row.key !== key),
    }))
  return (
    <Motion>
      {last.shown.map(({ key, child, leaving }) => (
        <RowContext
          key={key}
          value={{ order, passed: passed.includes(key), still, leaving, gone: () => gone(key) }}
        >
          {child}
        </RowContext>
      ))}
    </Motion>
  )
}

const TAGS = {
  li: m.li,
  section: m.section,
  div: m.div,
  tr: m.tr,
  ul: m.ul,
  p: m.p,
  aside: m.aside,
} as const

/**
 * One row of `Rows`, or a group of rows, or something else that comes and goes. `way`: how
 * it does. On its way out it is out of reach; a padding of its own stays open.
 */
export function Row({
  as = 'li',
  way = 'box',
  ...props
}: Omit<HTMLMotionProps<'li'>, 'initial' | 'animate' | 'variants' | 'layout'> & {
  as?: keyof typeof TAGS
  way?: keyof typeof WAYS
}) {
  const { order, passed, still, leaving, gone } = use(RowContext)!
  const { loaded } = use(MotionContext)
  const from = useFrom('away')
  const own = useRef<HTMLLIElement>(null)
  // In sight, or so near that a change can bring it there.
  const [near, setNear] = useState<boolean>()
  // The order it last glided to. Until it takes the next one the library does not
  // measure it, and it is simply in its new place. So not in a change that is not shown.
  const [glided, setGlided] = useState(order)
  if (near && !passed && !still && glided !== order) setGlided(order)

  useEffect(() => {
    if (!from || typeof IntersectionObserver === 'undefined') return
    const root = own.current!.closest('.scroll-contained')
    const watch = new IntersectionObserver(([now]) => setNear(now!.isIntersecting), {
      root,
      rootMargin: '200px',
    })
    watch.observe(own.current!)
    return () => watch.disconnect()
  }, [from])
  useLayoutEffect(() => {
    if (!from) loaded?.arrive(own.current!)
  }, [from, loaded])
  useLayoutEffect(() => {
    if (order && passed && from) loaded?.play(own.current!, 'row')
  }, [order, passed, from, loaded])

  const Tag = TAGS[as] as typeof m.li
  return (
    <Tag
      {...props}
      ref={own}
      data-far={(from && near === false) || undefined}
      inert={leaving}
      variants={WAYS[way]}
      custom={own}
      initial={still ? false : from && way !== 'box' ? 'coming' : from}
      animate={leaving ? 'away' : 'here'}
      onAnimationComplete={(now) => {
        if (now === 'away') gone()
        // The library would take it off with the next drawing, whenever that is.
        else own.current?.style.removeProperty('overflow')
      }}
      layout={from ? 'position' : false}
      layoutDependency={glided}
      transition={{ layout: GLIDE }}
    />
  )
}
