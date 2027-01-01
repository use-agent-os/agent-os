/**
 * When the press began that is answered now, for what has to have stood by then and not only
 * at the click (lib/answer-press.ts). Listens until `stop`.
 *
 * Asked of the click itself, so that no end of a press has to be seen: it may be let go where
 * nobody hears of it, or held while the window loses the focus. Enter clicks at once, and a
 * click that assistive technology makes has no press: both begin now.
 */
export function watchPresses(): { began: () => number; stop: () => void } {
  let pointer: number | null = null
  let space: number | null = null
  let began: number | null = null
  const isSpace = (e: Event) => e instanceof KeyboardEvent && e.key === ' '
  const pointerDown = (e: Event) => {
    pointer = e.timeStamp
  }
  const keyDown = (e: Event) => {
    began = null
    // A repeat of one that was not seen to begin, or not since the focus went, is old.
    if (isSpace(e)) space = (e as KeyboardEvent).repeat ? (space ?? -Infinity) : e.timeStamp
  }
  const keyUp = (e: Event) => {
    const ended = space
    // Its click comes right after.
    if (isSpace(e)) setTimeout(() => (space = space === ended ? null : space))
  }
  // No click comes of a Space any more, unless it repeats. One does come of a pointer.
  const blur = () => {
    space = null
  }
  // Only a pointer counts its clicks.
  const click = (e: Event) => {
    began = (e as MouseEvent).detail > 0 ? pointer : space
  }
  const listeners = [
    ['pointerdown', pointerDown],
    ['keydown', keyDown],
    ['keyup', keyUp],
    ['blur', blur],
    ['click', click],
  ] as const
  for (const [type, listener] of listeners) window.addEventListener(type, listener, true)
  return {
    began: () => began ?? performance.now(),
    stop: () => {
      for (const [type, listener] of listeners) window.removeEventListener(type, listener, true)
    },
  }
}
