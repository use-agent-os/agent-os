import { useCallback, useLayoutEffect, useRef, type FocusEvent } from 'react'

/**
 * Keeps the keyboard's place while rows move: a ticket that changes its stage
 * leaves one list and enters another, and the focused element goes with it. One
 * that left every list shown leaves the keyboard at the heading of the lists
 * (`#ghv-tickets`), once *settled*: no list is being read any more.
 */
export function useKeepFocus(settled: boolean) {
  const root = useRef<HTMLDivElement>(null)
  /** The ticket the keyboard is in; null when it is anywhere else. */
  const last = useRef<string | null>(null)

  /** To the ticket's row; when it is in no list shown, *orLists*, to their heading. */
  const focusTicket = useCallback((ticketId: string, orLists: boolean) => {
    const buttons = root.current?.querySelectorAll<HTMLElement>('button[data-ticket]') ?? []
    const row = [...buttons].find((el) => el.dataset.ticket === ticketId)
    const target =
      row ?? (orLists ? root.current?.querySelector<HTMLElement>('#ghv-tickets') : null)
    target?.focus({ preventScroll: true })
  }, [])

  useLayoutEffect(() => {
    if (last.current && document.activeElement === document.body) focusTicket(last.current, settled)
  })

  const onFocus = useCallback((event: FocusEvent) => {
    const row = event.target.closest('.ghv-ticket')
    last.current = row?.querySelector<HTMLElement>('button[data-ticket]')?.dataset.ticket ?? null
  }, [])

  const onBlur = useCallback((event: FocusEvent) => {
    const left = event.target
    window.setTimeout(() => {
      const now = document.activeElement
      // On nothing, with what was left still there: the user moved away, the row
      // did not. On something outside the page: it is not ours to take back.
      const away = now === document.body ? left.isConnected : !root.current?.contains(now)
      if (away) last.current = null
    }, 0)
  }, [])

  /** The keyboard goes on at this ticket, also when its row is somewhere else by now. */
  const goOnAt = useCallback(
    (ticketId: string) => {
      if (document.activeElement !== document.body) return
      last.current = ticketId
      focusTicket(ticketId, settled)
    },
    [focusTicket, settled],
  )

  return { root, onFocus, onBlur, goOnAt }
}
