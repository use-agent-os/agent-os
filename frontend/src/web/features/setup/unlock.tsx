import { create } from 'zustand'
import { t } from '@/i18n'
import '@/i18n/en/webSetup'
import { unlockState, useOperatorStanding, type OperatorStanding } from '@/lib/operator-standing'
import { Button } from '@/web/components/ui/button'

// Asking the owner to unlock this browser. The form is in ONE dialog that the shell owns
// (UnlockDialog.tsx, loaded when it is first asked for); what needs the proof opens it.

export const UNLOCK_COMMAND = 'agentos console --unlock'

/** Where the console stands: whether this browser proved it is the operator. */
export function useUnlock() {
  const standing = useOperatorStanding()
  return { standing, state: unlockState(standing) }
}

export interface UnlockAsk {
  /** What it is opened from; else what has the focus. */
  from?: HTMLElement
  /** Puts the focus back where *from* is gone by then: a dialog that made way for this one. */
  back?: () => void
  /** The browser is proved and the dialog closed: the focus goes where this puts it. */
  onProved?: () => void
}

interface Asked extends UnlockAsk {
  /** Around *from*, from the inside out: what can take the focus once *from* is gone. */
  around: HTMLElement[]
  /** `data-unlock-place` of the card it is in: that is found again if it is drawn anew. */
  place: string | null
  /** What the gateway had said by then: only what it says after that closes the dialog. */
  standing: OperatorStanding | null
}

export const useUnlockDialog = create<{
  open: boolean
  asked: Asked
  /** The refusal of an unlock link was shown: once is enough. */
  told: boolean
}>(() => ({ open: false, asked: { around: [], place: null, standing: null }, told: false }))

export function openUnlock(ask: UnlockAsk = {}): void {
  const active = document.activeElement
  const from = ask.from ?? (active instanceof HTMLElement ? active : document.body)
  const around: HTMLElement[] = []
  for (let el = from.parentElement; el; el = el.parentElement) {
    if (el.hasAttribute('tabindex')) around.push(el)
  }
  const place = from.closest<HTMLElement>('[data-unlock-place]')?.dataset.unlockPlace ?? null
  const standing = useOperatorStanding.getState()
  useUnlockDialog.setState({ open: true, asked: { ...ask, from, around, place, standing } })
}

const unfocused = () => !document.activeElement || document.activeElement === document.body

/** How long a card may take to come back: unlocking connects anew, and the list is read again. */
const COMES_BACK_MS = 3000

/** Once the dialog is gone: the focus goes back to where it was opened from. */
export function leaveUnlock({ from, around, place, back, onProved }: Asked, proved: boolean): void {
  if (proved) onProved?.()
  if (unfocused() && from !== document.body) from?.focus({ preventScroll: true })
  if (unfocused()) back?.()
  if (!unfocused()) return
  const again = () =>
    place && document.querySelector<HTMLElement>(`[data-unlock-place="${CSS.escape(place)}"]`)
  const rest = around.find((el) => el.isConnected) ?? document.getElementById('main-content')
  const target = again() || rest
  target?.focus({ preventScroll: true })
  if (!place || target !== rest) return
  const until = performance.now() + COMES_BACK_MS
  const timer = setInterval(() => {
    const there = again()
    // Whoever moved on meanwhile is left alone.
    const waits = document.activeElement === rest || unfocused()
    if (there && waits) there.focus({ preventScroll: true })
    if (there || !waits || performance.now() > until) clearInterval(timer)
  }, 50)
}

/** The small prompt's button: **Unlock**. */
export function UnlockButton() {
  return (
    <Button
      size="sm"
      variant="outline"
      aria-haspopup="dialog"
      onClick={(e) => openUnlock({ from: e.currentTarget })}
    >
      {t('webSetup.unlock')}
    </Button>
  )
}
