import { Slot } from '@radix-ui/react-slot'
import { createContext, use, useId, useMemo, type ReactElement } from 'react'
import { MotionContext } from './motion-state'

/**
 * How the mark gets to another item: it glides there, it is quick because the arrow keys
 * lead it, or it is simply there.
 */
export type Pace = 'glide' | 'quick' | 'still'

interface Menu {
  id: string
  pace: Pace
}
const MenuContext = createContext<Menu | null>(null)

/**
 * Around the element that holds the items of a menu. Its mark belongs to this one menu,
 * for as long as it is drawn: two of them never share a mark, and one that opens again
 * starts anew. The mark goes by its place in that element, so what moves the whole menu
 * (a page that scrolls, a notice above it) does not move the mark in it.
 */
export function Marks({ pace = 'glide', children }: { pace?: Pace; children: ReactElement }) {
  const id = useId()
  return (
    <MenuContext value={useMemo(() => ({ id, pace }), [id, pace])}>
      <Slot data-marks="">{children}</Slot>
    </MenuContext>
  )
}

export interface MarkProps {
  /** The menu it belongs to, where there is no `Marks` around it. */
  of?: string
  className?: string
  /** In pixels. Given here and not in a stylesheet where the items differ in size: the
      library keeps the corners round only if it knows them. */
  radius?: number
}

/**
 * The mark of the current item of a menu, drawn inside that item. When another item
 * draws the mark of the same menu, it glides there from the last one.
 */
export function Mark({ of, className = 'menu-mark', radius }: MarkProps) {
  const { loaded, reduced } = use(MotionContext)
  const menu = use(MenuContext)
  const id = of ?? menu?.id
  const pace = menu?.pace ?? 'glide'
  if (loaded && !reduced && id && pace !== 'still') {
    return <loaded.MovingMark id={id} className={className} radius={radius} pace={pace} />
  }
  return <span aria-hidden className={className} style={{ borderRadius: radius }} />
}
