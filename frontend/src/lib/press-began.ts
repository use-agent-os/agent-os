/**
 * When the press that is going on began, for what has to have stood by then and not only at
 * the click (lib/answer-press.ts). Listens until `stop`.
 *
 * A pointer and Space click when they are let go. Enter clicks at once and is not noted, nor
 * is there a press to a click that assistive technology makes: both begin now.
 */
export function watchPresses(): { began: () => number; stop: () => void } {
  let press: { at: number; by: string | number } | null = null
  /** The key, or which pointer. */
  const by = (e: Event) => (e instanceof KeyboardEvent ? e.key : (e as PointerEvent).pointerId)
  const down = (e: Event) => {
    if (e instanceof KeyboardEvent && (e.key !== ' ' || e.repeat)) return
    press = { at: e.timeStamp, by: by(e) }
  }
  // Wherever it ends, or is taken away, but not with something else that is let go, nor with
  // the blur of the field that had the focus. Its click comes right after.
  const over = (e: Event) => {
    const ended = press
    if (e.type === 'blur' ? e.target !== e.currentTarget : by(e) !== ended?.by) return
    setTimeout(() => {
      if (press === ended) press = null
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
    began: () => press?.at ?? performance.now(),
    stop: () => {
      for (const [type, listener] of listeners) window.removeEventListener(type, listener, true)
    },
  }
}
