import { useEffect } from 'react'
import { useSetupProposals } from '@/lib/setup-proposals-store'

/** Ask for the page's unlock bar while `active` (one bar serves every card and form). */
export function useWantUnlock(active: boolean): void {
  useEffect(() => {
    if (!active) return
    useSetupProposals.setState((s) => ({ unlockWanted: s.unlockWanted + 1 }))
    return () =>
      useSetupProposals.setState((s) => ({ unlockWanted: Math.max(0, s.unlockWanted - 1) }))
  }, [active])
}
