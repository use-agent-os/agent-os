import { useEffect, useLayoutEffect, useMemo, useState, type ReactNode } from 'react'
import { useMediaQuery } from '@/web/shell/use-media-query'
import { MotionContext, type Loaded } from './motion-state'

/**
 * What moves the console, once, around all of it. The library loads after the first
 * paint. Until then, and with "reduce motion", nothing waits for it: what comes is
 * there, what goes is gone.
 */
export function MotionProvider({ children }: { children: ReactNode }) {
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const reduced = useMediaQuery('(prefers-reduced-motion: reduce)')

  useEffect(() => {
    let gone = false
    import('./features').then(
      (features) => {
        if (!gone) setLoaded(features)
      },
      // Not loaded (the console was updated, no network): it works without.
      () => {},
    )
    return () => {
      gone = true
    }
  }, [])

  useLayoutEffect(() => loaded?.reduce(reduced), [loaded, reduced])

  return (
    <MotionContext value={useMemo(() => ({ loaded, reduced }), [loaded, reduced])}>
      {children}
    </MotionContext>
  )
}
