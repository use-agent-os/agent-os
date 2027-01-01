import { lazy, Suspense, useEffect, useState } from 'react'
import { useLocation } from 'react-router'
import { useOperatorStanding } from '@/lib/operator-standing'
import { openUnlock, useUnlockDialog } from './unlock'

const UnlockDialog = lazy(async () => ({ default: (await import('./UnlockDialog')).UnlockDialog }))

/**
 * The console's one unlock dialog, mounted by the shell and loaded when it is first asked
 * for. An unlock link that was refused opens it by itself, once, so that it says so.
 */
export function UnlockDialogHost() {
  const open = useUnlockDialog((s) => s.open)
  const [asked, setAsked] = useState(false)
  if (open && !asked) setAsked(true)

  // Back leaves the dialog with the page it was opened on.
  const { pathname } = useLocation()
  useEffect(() => () => useUnlockDialog.setState({ open: false }), [pathname])

  const refused = useOperatorStanding((s) => s.known && (s.linkInvalid || s.linkUnusable))
  useEffect(() => {
    if (!refused || useUnlockDialog.getState().told) return
    useUnlockDialog.setState({ told: true })
    // This browser was unlocked already: the link was not needed.
    if (!useOperatorStanding.getState().proved) openUnlock()
  }, [refused])

  return asked ? (
    <Suspense fallback={null}>
      <UnlockDialog />
    </Suspense>
  ) : null
}
