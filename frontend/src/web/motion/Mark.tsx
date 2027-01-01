import { use } from 'react'
import { MotionContext } from './motion-state'

export interface MarkProps {
  /** The menu it belongs to. */
  of: string
  className: string
}

/**
 * The mark of the current item of a menu, drawn inside that item. When another item
 * draws the mark of the same menu, it glides there from the last one.
 */
export function Mark(props: MarkProps) {
  const { loaded, reduced } = use(MotionContext)
  if (loaded && !reduced) return <loaded.MovingMark {...props} />
  return <span aria-hidden className={props.className} />
}
