import type { HTMLMotionProps } from 'motion/react'
import * as m from 'motion/react-m'
import {
  createContext,
  isValidElement,
  use,
  useState,
  type ReactElement,
  type ReactNode,
} from 'react'
import { Motion } from './Motion'
import { useFrom } from './motion-state'
import { box, FEW_ROWS, GLIDE } from './presets'

interface Shown {
  key: string
  child: ReactElement
  /** It is gone from the list and still closes its box. */
  leaving: boolean
}

interface InList {
  /** Goes up when rows that stay changed places: only then is anything measured. */
  order: number
  /** The last change is not shown as one: a filter was typed, or half of the list went. */
  still: boolean
  leaving: boolean
  gone(): void
}
const RowContext = createContext<InList>({ order: 0, still: true, leaving: false, gone() {} })

/** What changed between two drawings of a list. */
export function compare(
  before: readonly string[],
  after: readonly string[],
): { moved: boolean; count: number } {
  const had = new Set(before)
  const has = new Set(after)
  const stayed = before.filter((key) => has.has(key))
  const stays = after.filter((key) => had.has(key))
  return {
    moved: stayed.some((key, i) => key !== stays[i]),
    count: before.length - stayed.length + (after.length - stays.length),
  }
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

function rowsOf(children: ReactNode): Shown[] {
  return (Array.isArray(children) ? children.flat() : [children]).flatMap((child) =>
    isValidElement(child) && child.key !== null ? [{ key: child.key, child, leaving: false }] : [],
  )
}

/**
 * The rows of a list that comes and goes: a row that is gone leaves and the ones below
 * close the gap, a new one makes its room, and rows that change places glide there.
 * The first rows are simply there. `quiet`: when this changes, the change is not shown
 * (the text of a filter).
 *
 * Not the library's AnimatePresence: it puts a leaving row back by its number, so one
 * that comes above it at the same moment sends it across its neighbour.
 */
export function Rows({ quiet = null, children }: { quiet?: string | null; children: ReactNode }) {
  const moves = useFrom('away') !== false
  const [last, setLast] = useState(() => {
    const rows = rowsOf(children)
    return { children, quiet, rows, shown: rows, order: 0, still: true }
  })
  // At every drawing, not only when a row goes: what leaves is what was last seen.
  if (last.children !== children || last.quiet !== quiet) {
    const rows = rowsOf(children)
    const { moved, count } = compare(
      last.rows.map((row) => row.key),
      rows.map((row) => row.key),
    )
    const still = !moves || last.quiet !== quiet || count > FEW_ROWS
    const kept = still ? rows : withLeaving(last.shown, rows)
    // One goes while others change places: what is below the list would be up at once
    // and rows on their way be drawn over it. Then all of it is simply as it is now.
    const both = moved && kept.some((row) => row.leaving)
    const order = moved && !still && !both ? last.order + 1 : last.order
    setLast({ children, quiet, rows, shown: both ? rows : kept, order, still: still || both })
  }
  const { order, still } = last
  const gone = (key: string) =>
    setLast((now) => ({
      ...now,
      shown: now.shown.filter((row) => !row.leaving || row.key !== key),
    }))
  return (
    <Motion>
      {last.shown.map(({ key, child, leaving }) => (
        <RowContext key={key} value={{ order, still, leaving, gone: () => gone(key) }}>
          {child}
        </RowContext>
      ))}
    </Motion>
  )
}

const TAGS = { li: m.li, section: m.section } as const

/** One row of `Rows`, or a group of rows. On its way out nothing in it can be reached. */
export function Row({
  as = 'li',
  ...props
}: Omit<HTMLMotionProps<'li'>, 'initial' | 'animate' | 'variants' | 'layout'> & {
  as?: keyof typeof TAGS
}) {
  const { order, still, leaving, gone } = use(RowContext)
  const from = useFrom('away')
  const Tag = TAGS[as] as typeof m.li
  return (
    <Tag
      {...props}
      inert={leaving}
      variants={box}
      initial={still ? false : from}
      animate={leaving ? 'away' : 'here'}
      onAnimationComplete={(now) => {
        if (now === 'away') gone()
      }}
      // Its new place is measured only where it can glide there.
      layout={from ? 'position' : false}
      layoutDependency={order}
      transition={{ layout: GLIDE }}
    />
  )
}
