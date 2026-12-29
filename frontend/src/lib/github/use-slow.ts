import { useEffect, useState } from 'react'

/** After this long without an answer a dialog can be left. */
const PATIENCE_MS = 10_000

/** Whether a request that is on its way (*busy*) has been so for longer than one waits. */
export function useSlow(busy: boolean): boolean {
  const [slow, setSlow] = useState(false)
  useEffect(() => {
    if (!busy) return
    const timer = window.setTimeout(() => setSlow(true), PATIENCE_MS)
    return () => {
      window.clearTimeout(timer)
      setSlow(false)
    }
  }, [busy])
  return busy && slow
}
