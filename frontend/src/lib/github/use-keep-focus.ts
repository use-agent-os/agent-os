import { useCallback, useEffect, useLayoutEffect, useRef, type FocusEvent } from 'react'

const DIALOG = '[role="dialog"], [role="alertdialog"]'
const dialogOf = (el: Element | null) => el?.closest(DIALOG) ?? null

/**
 * Calls *gone* when *dialog* left the page and gave the keyboard back, *left*
 * when the keyboard went somewhere else before that. Returns the unsubscribe.
 */
function watchDialog(dialog: Element, gone: () => void, left: () => void): () => void {
  let timer: number | undefined
  const observer = new MutationObserver(() => {
    if (dialog.isConnected) return
    observer.disconnect()
    // After the dialog's own return of the focus, which waits a turn too.
    timer = window.setTimeout(gone, 0)
  })
  const onFocusIn = (event: Event) => {
    if (!dialogOf(event.target as Element)) left()
  }
  observer.observe(document.body, { childList: true, subtree: true })
  document.addEventListener('focusin', onFocusIn)
  return () => {
    observer.disconnect()
    document.removeEventListener('focusin', onFocusIn)
    window.clearTimeout(timer)
  }
}

/**
 * Keeps the keyboard's place while rows move: a ticket that changes its stage
 * leaves one list and enters another, and the focused element goes with it. One
 * that left every list shown leaves the keyboard at the heading of the lists,
 * once *settled*: no list is being read any more. A dialog opened over the page
 * (the command palette) keeps the place too, for when it closes.
 *
 * *row*: the selector of a ticket's row, which holds a `button[data-ticket]`.
 * *lists*: that of the heading of the lists.
 */
export function useKeepFocus({
  settled,
  row: rowSelector,
  lists,
}: {
  settled: boolean
  row: string
  lists: string
}) {
  const root = useRef<HTMLDivElement>(null)
  /** The ticket the keyboard is in, or was in below a dialog; null when it is anywhere else. */
  const last = useRef<string | null>(null)
  const now = useRef(settled)
  const unwatch = useRef<() => void>(() => {})

  /** To the ticket's row; when it is in no list shown, *orLists*, to their heading. */
  const focusTicket = useCallback(
    (ticketId: string, orLists: boolean) => {
      const buttons = root.current?.querySelectorAll<HTMLElement>('button[data-ticket]') ?? []
      const row = [...buttons].find((el) => el.dataset.ticket === ticketId)
      const target = row ?? (orLists ? root.current?.querySelector<HTMLElement>(lists) : null)
      target?.focus({ preventScroll: true })
    },
    [lists],
  )

  useLayoutEffect(() => {
    now.current = settled
    if (last.current && document.activeElement === document.body) focusTicket(last.current, settled)
  })
  useEffect(() => () => unwatch.current(), [])

  const onFocus = useCallback(
    (event: FocusEvent) => {
      const row = event.target.closest(rowSelector)
      last.current = row?.querySelector<HTMLElement>('button[data-ticket]')?.dataset.ticket ?? null
    },
    [rowSelector],
  )

  const onBlur = useCallback(
    (event: FocusEvent) => {
      const left = event.target
      const look = () => {
        unwatch.current()
        const active = document.activeElement
        const dialog = dialogOf(active)
        if (last.current && dialog && !root.current?.contains(dialog)) {
          unwatch.current = watchDialog(dialog, look, () => {
            unwatch.current()
            if (!root.current?.contains(document.activeElement)) last.current = null
          })
          return
        }
        // On nothing, with what was left still there: the user moved away, the row
        // did not. On something outside the page: it is not ours to take back.
        const nowhere = active === document.body
        if (nowhere ? left.isConnected : !root.current?.contains(active)) last.current = null
        else if (nowhere && last.current) focusTicket(last.current, now.current)
      }
      window.setTimeout(look, 0)
    },
    [focusTicket],
  )

  /** The keyboard goes on at this ticket, also when its row is somewhere else by now. */
  const goOnAt = useCallback(
    (ticketId: string) => {
      if (document.activeElement !== document.body) return
      last.current = ticketId
      focusTicket(ticketId, settled)
    },
    [focusTicket, settled],
  )

  return { root, onFocus, onBlur, focusTicket, goOnAt }
}
