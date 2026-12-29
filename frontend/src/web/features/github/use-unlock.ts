import { useCallback, useEffect, useRef, useState } from 'react'
import { unlockState, useOperatorStanding } from '@/lib/operator-standing'
export { useOwnerProof } from '@/lib/github/owner-proof'
import { useWantUnlock } from '@/lib/useWantUnlock'

// Unlocking this browser, where the owner's proof (`lib/github/owner-proof.ts`) is missing.

export const UNLOCK_COMMAND = 'agentos console --unlock'

/** Bring up the shell's unlock bar and move to it; *onProved* once it did its work. */
export function useUnlockBar(onProved?: () => void): () => void {
  const proved = unlockState(useOperatorStanding()) === 'proved'
  const [wanted, setWanted] = useState(false)
  if (wanted && proved) setWanted(false)
  useWantUnlock(wanted)
  const asked = useRef(false)
  useEffect(() => {
    if (!proved || !asked.current) return
    asked.current = false
    onProved?.()
  }, [proved, onProved])
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearInterval(timer.current), [])
  return useCallback(() => {
    asked.current = true
    setWanted(true)
    window.clearInterval(timer.current)
    let tries = 0
    // The bar loads when it is first asked for.
    timer.current = window.setInterval(() => {
      const bar = document.getElementById('sp-unlock-bar')
      if (!bar && ++tries < 60) return
      window.clearInterval(timer.current)
      bar?.scrollIntoView({ block: 'center' })
      bar?.querySelector<HTMLInputElement>('input')?.focus({ preventScroll: true })
    }, 50)
  }, [])
}
