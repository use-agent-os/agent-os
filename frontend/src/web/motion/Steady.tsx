import { createContext, use, useLayoutEffect, useMemo, useReducer, type ReactNode } from 'react'
import { MotionContext } from './motion-state'

const Waiting = createContext<(by: 1 | -1) => void>(() => {})

/**
 * A part of the page that can hold a request. While one waits in it, nothing in it moves:
 * what opens, closes, comes or goes does so at once, and what is on its way arrives. So
 * the answers stand in their place from the first moment they are seen. What holds them
 * says so (`useSteady`), or the page does (`still`).
 */
export function Steady({
  still: always = false,
  children,
}: {
  still?: boolean
  children: ReactNode
}) {
  const motion = use(MotionContext)
  const [waiting, change] = useReducer((count: number, by: 1 | -1) => count + by, 0)
  const still = always || waiting > 0
  return (
    <Waiting value={change}>
      <MotionContext
        value={useMemo(() => (still ? { ...motion, reduced: true } : motion), [still, motion])}
      >
        {children}
      </MotionContext>
    </Waiting>
  )
}

/** Called by what holds the answers of a request, while it waits for one. */
export function useSteady(waits: boolean): void {
  const change = use(Waiting)
  // Before paint: the request and the stillness around it come together.
  useLayoutEffect(() => {
    if (!waits) return
    change(1)
    return () => change(-1)
  }, [waits, change])
}
