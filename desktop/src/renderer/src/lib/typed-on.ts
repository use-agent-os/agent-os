/** So long without a key, and nobody is still typing for what has gone. */
export const TYPED_ON_MS = 10_000
/** After such a pause a key is meant for where the owner's own key led the focus. */
export const MEANT_MS = 1_000

export const isField = (el: Element | null): el is HTMLElement =>
  el instanceof HTMLElement && (el.isContentEditable || el.matches('input, textarea, select'))

/** Keys that are typed, and the one an input method shows in their place. */
const TYPED = /^(.|Enter|Backspace|Process)$/u
const MOVES = /^(Tab|Arrow|Home|End|Page)/
const MODIFIER = /^(Shift|Control|Alt|Meta|CapsLock)$/

let stop: (() => void) | null = null

/**
 * Something that took a password or a key has gone by itself, under the hand that types. What
 * is typed on is meant for nobody: it goes nowhere, presses nothing, and what takes the focus
 * by itself (the chat does whenever it is drawn anew) gives it up at once.
 *
 * It ends with what is no part of typing: the pointer, a shortcut the app took, another
 * window, or a pause. Tab is a part of it, between two passwords. It moves the focus, and what
 * is typed there counts after a short pause; so the keyboard alone is enough to go on.
 */
export function dropTypedOn(): void {
  stop?.()
  // Who types in a field above it, in Settings say, was not typing for what has gone.
  const other = isField(document.activeElement) ? document.activeElement : null
  let timer = 0
  let last = performance.now()
  /** A key moves the focus now: once, and not what comes after that. */
  let moving = false
  /** What the owner's own key gave the focus to, until it goes anywhere by itself. */
  let led: Element | null = null
  let shortcut: KeyboardEvent | null = null
  const end = () => {
    if (stop === end) stop = null
    window.clearTimeout(timer)
    for (const [type, listener] of listeners)
      window.removeEventListener(type, listener as EventListener, true)
  }
  const wait = () => {
    window.clearTimeout(timer)
    timer = window.setTimeout(end, TYPED_ON_MS)
  }
  const giveUp = (el: Element | null) => {
    if (el instanceof HTMLElement) el.blur()
    // A box that had the focus keeps the caret, and a paste would go there.
    window.getSelection()?.removeAllRanges()
  }
  const onFocusIn = (e: FocusEvent) => {
    const el = e.target as Element
    if (shortcut?.defaultPrevented) return end()
    const moved = moving
    // A dialog's sheet only hands it on to its first field.
    if (!el.matches('[aria-modal="true"]')) moving = false
    led = moved ? el : null
    if (moved || el === other) return
    // A dialog that asks something begins on a button of its own, not in a field.
    if (el.closest('[aria-modal="true"]') && !isField(el)) return
    giveUp(el)
  }
  const onKeyDown = (e: KeyboardEvent) => {
    wait()
    if (MODIFIER.test(e.key)) return
    const meant = e.timeStamp - last >= MEANT_MS
    last = e.timeStamp
    moving = false
    const at = document.activeElement
    if (e.metaKey) {
      // Whether it was one shows once the page has had it. It may move the focus before that.
      shortcut = e
      setTimeout(() => {
        shortcut = null
        if (e.defaultPrevented) end()
      })
    } else if (MOVES.test(e.key)) {
      moving = true
      setTimeout(() => (moving = false))
    } else if (TYPED.test(e.key) && !e.ctrlKey && !(other && at === other)) {
      const press = at !== document.body && (e.key === 'Enter' || e.key === ' ')
      if (meant && at === led && (isField(at) || press)) return end()
      // A button that took the focus by itself may be pressed, but that ends nothing.
      if (meant && press && !isField(at)) return
      e.preventDefault()
      e.stopPropagation()
    }
  }
  // Space clicks as it is let go, however long it was held.
  const onKeyUp = (e: KeyboardEvent) => {
    if (!MODIFIER.test(e.key)) last = e.timeStamp
  }
  const onInput = (e: Event) => {
    if (!other || e.target !== other) e.preventDefault()
  }
  // Without a pointer: assistive technology, or a key.
  const onClick = (e: MouseEvent) => {
    if (e.timeStamp - last >= MEANT_MS) end()
  }
  const onBlur = (e: FocusEvent) => {
    // Tab leaves the page after its last control. A frame in the page that takes the focus is
    // no other window either.
    if (e.target instanceof Element || moving) return
    if (document.hasFocus()) giveUp(document.activeElement)
    else end()
  }
  const listeners = [
    ['focusin', onFocusIn],
    ['keydown', onKeyDown],
    ['keyup', onKeyUp],
    ['beforeinput', onInput],
    ['pointerdown', end],
    ['click', onClick],
    ['blur', onBlur],
  ] as const
  for (const [type, listener] of listeners)
    window.addEventListener(type, listener as EventListener, true)
  wait()
  stop = end
}
