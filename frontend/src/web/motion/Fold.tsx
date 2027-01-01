import { use, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { MotionContext, ReaderContext } from './motion-state'

/**
 * A part that opens and closes, whatever its size: down (`y`), or to the side (`x`) in a
 * row. It is drawn with its first opening and stays, so what was open inside is open
 * again; closed, it is out of reach.
 *
 * `was`: how it stood before it was first drawn, when that is not what `open` says.
 */
export function Fold({
  open,
  was = open,
  axis = 'y',
  className,
  children,
}: {
  open: boolean
  was?: boolean
  axis?: 'x' | 'y'
  className?: string
  children: ReactNode
}) {
  const { loaded, reduced } = use(MotionContext)
  const reader = use(ReaderContext)
  const el = useRef<HTMLDivElement>(null)
  const stands = useRef(was)
  const going = useRef<ReturnType<NonNullable<typeof loaded>['fold']> | null>(null)
  // React writes this once; from then on the effect below has it.
  const [hidden] = useState(!was)
  const [drawn, setDrawn] = useState(open || was)
  if (open && !drawn) setDrawn(true)

  // Before paint: it starts from where it was seen.
  useLayoutEffect(() => {
    const part = el.current
    if (!part || stands.current === open) return
    stands.current = open
    const from = part.hidden
      ? { width: 0, height: 0, opacity: 0 }
      : {
          width: part.offsetWidth,
          height: part.offsetHeight,
          opacity: +getComputedStyle(part).opacity,
        }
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
      if (!open) reader?.closed(part)
    }
    if (moves) going.current = loaded.fold(part, axis, from, open, arrived)
    else arrived()
  }, [open, drawn, axis, loaded, reduced, reader])

  useLayoutEffect(() => {
    if (reduced) going.current?.complete()
  }, [reduced])

  return drawn ? (
    <div ref={el} hidden={hidden} data-fold={axis} className={className}>
      {children}
    </div>
  ) : null
}
