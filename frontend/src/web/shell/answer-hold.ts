// Answers that just moved take no press for a moment. A second click of a double
// click, or a tap that was already on its way, otherwise lands on whatever has come
// to lie under it, and "Allow once" can be that. The buttons stay as they look, keep
// the focus and are not announced as disabled: the press is only not taken.
//
// One hold for the whole console: when a request comes or goes in one list, the
// tray, the chat and the Inbox can all shift.

/** Longer than a double click takes by any system's default. */
export const HOLD_MS = 500

let release: ReturnType<typeof setTimeout> | null = null
/** The press now going on began while the answers were held (or is a key kept down). */
let refused = false

/** The answers have moved, or are about to: take no press for `HOLD_MS` from now. */
export function holdAnswers(): void {
  if (release !== null) clearTimeout(release)
  release = setTimeout(() => {
    release = null
  }, HOLD_MS)
}

export function answersHeld(): boolean {
  return release !== null
}

/** Handlers for the element around the answers, in the capture phase. */
export const heldPresses = {
  onPointerDownCapture: () => {
    refused = answersHeld()
  },
  onKeyDownCapture: (e: { repeat: boolean }) => {
    refused = e.repeat || answersHeld()
  },
  onClickCapture: (e: { preventDefault(): void; stopPropagation(): void }) => {
    const take = !refused && !answersHeld()
    refused = false
    if (take) return
    e.preventDefault()
    e.stopPropagation()
  },
}

/** Whether Enter in a field of a request may send it: not at once, and not a key kept down. */
export function enterSends(e: { key: string; repeat: boolean }): boolean {
  return e.key === 'Enter' && !e.repeat && !answersHeld()
}
