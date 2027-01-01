import { useEffect, useState } from 'react'

/** How long a first press waits for the one that confirms it. */
const ARM_RESET_MS = 4000

/**
 * For a button that asks once more in its own place: whether the next press acts. That
 * holds for *what* was on the screen at the first press; any change of it takes the first
 * press back, and so does a little time.
 */
export function useArmed(what: string): [boolean, (armed: boolean) => void] {
  const [armedFor, setArmedFor] = useState<string | null>(null)
  if (armedFor !== null && armedFor !== what) setArmedFor(null)
  useEffect(() => {
    if (armedFor === null) return
    const id = window.setTimeout(() => setArmedFor(null), ARM_RESET_MS)
    return () => window.clearTimeout(id)
  }, [armedFor])
  return [armedFor !== null, (armed) => setArmedFor(armed ? what : null)]
}
