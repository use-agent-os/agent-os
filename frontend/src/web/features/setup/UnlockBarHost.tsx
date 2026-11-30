import { lazy, Suspense } from 'react'
import { selectWantsUnlock, useSetupProposals } from '@/lib/setup-proposals-store'

const UnlockBar = lazy(async () => ({
  default: (await import('./UnlockApprovals')).UnlockBar,
}))

/**
 * The page's one unlock bar, shown while a setup request waits or a page needs
 * it. Small on purpose: the bar itself (form and styles) loads only then.
 */
export function UnlockBarHost() {
  const wanted = useSetupProposals(selectWantsUnlock)
  if (!wanted) return null
  return (
    <Suspense fallback={null}>
      <UnlockBar />
    </Suspense>
  )
}
