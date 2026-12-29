import { useCallback, useEffect, useRef, useState } from 'react'
import { unlockState, useOperatorStanding, type UnlockState } from '@/lib/operator-standing'
import { useWantUnlock } from '@/lib/useWantUnlock'

// Proving that this browser is the owner's: what every dialog here asks before
// it stops a ticket or decides on a change. The gateway says in its hello
// whether it trusts this connection, and a refusal says it once more.

export const UNLOCK_COMMAND = 'agentos console --unlock'

export interface OwnerProof {
  standing: UnlockState
  /** The gateway would refuse a decision of this browser, or just has. */
  unproved: boolean
  /** An agent command is running: nobody is trusted until it ends, unlocked or not. */
  busy: boolean
  /** The gateway refused. *via*: why, when it said so. */
  refuse: (via?: string) => void
}

export function useOwnerProof(): OwnerProof {
  const standing = unlockState(useOperatorStanding())
  const [refused, setRefused] = useState<{ via?: string } | null>(null)
  const unproved = !!refused || (standing !== 'proved' && standing !== 'unknown')
  return {
    standing,
    unproved,
    busy: unproved && (standing === 'busy' || refused?.via === 'window'),
    refuse: useCallback((via) => setRefused({ via }), []),
  }
}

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
