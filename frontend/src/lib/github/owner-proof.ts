import { useCallback, useState } from 'react'
import { unlockState, useOperatorStanding, type UnlockState } from '@/lib/operator-standing'

// Whether this connection is the owner's: what every dialog asks before it stops a
// ticket or decides on a change. The gateway says in its hello whether it trusts this
// connection, and a refusal says it once more.

export interface OwnerProof {
  standing: UnlockState
  /** The gateway would refuse a decision made here, or just has. */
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
