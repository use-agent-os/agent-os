import { useEffect, useState } from 'react'
import type { SetupProposal } from '@/lib/setup-proposals-store'

const NONE: SetupProposal[] = []

/**
 * The setup proposals still waiting for a decision, for the attention badge.
 * The store loads on demand, after the first paint: the badge only needs it
 * once a gateway has told the console it has proposals (`setup-sync.ts`).
 */
export function useSetupPending(): readonly SetupProposal[] {
  const [pending, setPending] = useState<readonly SetupProposal[]>(NONE)
  useEffect(() => {
    const subscribed = import('@/lib/setup-proposals-store').then((m) => {
      const read = (items: Record<string, SetupProposal>) => setPending(m.pendingProposals(items))
      read(m.useSetupProposals.getState().items)
      return m.useSetupProposals.subscribe((s) => read(s.items))
    })
    return () => void subscribed.then((off) => off())
  }, [])
  return pending
}
