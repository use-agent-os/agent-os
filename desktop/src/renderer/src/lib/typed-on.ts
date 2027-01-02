/** So long without a key, and nobody is still typing for what has gone. */
export const TYPED_ON_MS = 10_000

const isField = (el: HTMLElement) => el.isContentEditable || el.matches('input, textarea, select')

let stop: (() => void) | null = null

/**
 * Something that took a password or a key has gone by itself, under the hand that types. What
 * is typed on is meant for nobody: it goes nowhere, and what takes the focus by itself (the
 * chat does whenever it is drawn anew) gives it up at once.
 *
 * It ends when the focus is the owner's again: with a click, Tab, a shortcut that did
 * something, or another window. And with a pause, so that assistive technology, which moves
 * the focus with none of these, is not kept out.
 */
export function dropTypedOn(): void {
  stop?.()
  let timer = 0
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
  const onFocusIn = (e: FocusEvent) => {
    const el = e.target
    if (!(el instanceof HTMLElement)) return
    if (shortcut?.defaultPrevented) return end()
    // A dialog that asks something begins on a button of its own, not in a field.
    if (el.closest('[aria-modal="true"]') && !isField(el)) return
    el.blur()
  }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Tab') return end()
    wait()
    if (e.metaKey) {
      // Whether it was one shows once the page has had it. It may move the focus before that.
      shortcut = e
      setTimeout(() => {
        shortcut = null
        if (e.defaultPrevented) end()
      })
    }
    if (e.metaKey || e.ctrlKey || document.activeElement !== document.body) return
    if (e.key.length > 1 && e.key !== 'Enter' && e.key !== 'Backspace') return
    e.preventDefault()
    e.stopPropagation()
  }
  const onBlur = (e: FocusEvent) => {
    if (e.target === window) end()
  }
  const listeners = [
    ['focusin', onFocusIn],
    ['keydown', onKeyDown],
    ['pointerdown', end],
    ['click', end],
    ['blur', onBlur],
  ] as const
  for (const [type, listener] of listeners)
    window.addEventListener(type, listener as EventListener, true)
  stop = end
  wait()
}
