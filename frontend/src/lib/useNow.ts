import { useEffect, useState } from 'react'

/**
 * The clock, re-read every `intervalMs` while `active`. A countdown passes its
 * deadline as `until`: the clock stops ticking once it is reached.
 */
export function useNow(intervalMs: number, active = true, until = Infinity): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    const tick = () => {
      const t = Date.now()
      setNow(t)
      if (t >= until) clearInterval(id)
    }
    const id = setInterval(tick, intervalMs)
    tick()
    return () => clearInterval(id)
  }, [intervalMs, active, until])
  return now
}
