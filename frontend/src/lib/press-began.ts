/**
 * When the press began that is answered now, for what has to have stood by then and not only
 * at the click (lib/answer-press.ts). Listens until `stop`.
 *
 * Asked of the click itself, so that no end of a press has to be seen: it may be let go where
 * nobody hears of it, or held while the window loses the focus. Enter clicks at once, again and
 * again while it is held: each of those began when the key went down. So does what a held key
 * does by itself. A click that assistive technology makes has no press: it begins now.
 */
export function watchPresses(): { began: () => number; stop: () => void } {
  let pointer: number | null = null
  let space: number | null = null
  let enter: number | null = null
  let key: number | null = null
  let began: number | null = null
  const isSpace = (e: Event) => e instanceof KeyboardEvent && e.key === ' '
  const pointerDown = (e: Event) => {
    pointer = e.timeStamp
  }
  const keyDown = (e: Event) => {
    // A repeat of one that was not seen to begin, or not since the focus went, is old.
    key = (e as KeyboardEvent).repeat ? (key ?? -Infinity) : e.timeStamp
    began = key
    if (isSpace(e)) space = key
    // With Cmd nobody hears of its end, and it clicks nothing.
    const { key: name, metaKey } = e as KeyboardEvent
    enter = name === 'Enter' && !metaKey ? key : null
  }
  const keyUp = (e: Event) => {
    const ended = space
    // Its click comes right after.
    if (isSpace(e)) setTimeout(() => (space = space === ended ? null : space))
    else enter = null
  }
  // No click comes of a Space any more, unless it repeats. One does come of a pointer.
  const blur = () => {
    space = null
    enter = null
    key = null
  }
  // What answers as the button goes down, like the ground around a sheet.
  const mouseDown = () => {
    began = pointer
  }
  // Only a pointer counts its clicks.
  const click = (e: Event) => {
    began = (e as MouseEvent).detail > 0 ? pointer : (space ?? enter)
  }
  const listeners = [
    ['pointerdown', pointerDown],
    ['mousedown', mouseDown],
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
