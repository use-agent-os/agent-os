/**
 * When the press that is going on began, for what has to have stood by then and not only at
 * the click (lib/answer-press.ts). Listens until `stop`.
 *
 * A pointer and Space click when they are let go. Enter clicks at once and is not noted, nor
 * is there a press to a click that assistive technology makes: both begin now.
 */
export function watchPresses(): { began: () => number; stop: () => void } {
  let began: number | null = null
  const other = (e: Event) => e instanceof KeyboardEvent && (e.key !== ' ' || e.repeat)
  const down = (e: Event) => {
    if (!other(e)) began = e.timeStamp
  }
  // Wherever it ends, or is taken away. Its click comes right after.
  const over = (e: Event) => {
    const ended = began
    if (!other(e))
      setTimeout(() => {
        if (began === ended) began = null
      })
  }
  const listeners = [
    ['pointerdown', down],
    ['keydown', down],
    ['pointerup', over],
    ['pointercancel', over],
    ['keyup', over],
    ['blur', over],
  ] as const
  for (const [type, listener] of listeners) window.addEventListener(type, listener, true)
  return {
    began: () => began ?? performance.now(),
    stop: () => {
      for (const [type, listener] of listeners) window.removeEventListener(type, listener, true)
    },
  }
}
