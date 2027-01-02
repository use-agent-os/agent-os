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
  let began: number | null = null
  /** The keys that are down, each with its own beginning: another one does not make it new. */
  const down = new Map<string, number>()
  // By its place on the keyboard: Shift makes another letter of the same key.
  const keyOf = (e: KeyboardEvent) => e.code || e.key
  const isSpace = (e: Event) => e instanceof KeyboardEvent && e.key === ' '
  const pointerDown = (e: Event) => {
    pointer = e.timeStamp
  }
  const keyDown = (e: KeyboardEvent) => {
    // A repeat of one that was not seen to begin, or not since the focus went, is old.
    const since = e.repeat ? (down.get(keyOf(e)) ?? -Infinity) : e.timeStamp
    down.set(keyOf(e), since)
    began = since
    if (isSpace(e)) space = since
    // With Cmd nobody hears of its end, and it clicks nothing.
    enter = e.key === 'Enter' && !e.metaKey ? since : null
  }
  const keyUp = (e: KeyboardEvent) => {
    enter = null
    const ended = down.get(keyOf(e)) ?? -Infinity
    down.delete(keyOf(e))
    if (!isSpace(e)) return
    // Its click comes right after.
    space = ended
    setTimeout(() => (space = space === ended ? null : space))
  }
  // No click comes of a Space any more, unless it repeats. One does come of a pointer.
  const blur = () => {
    space = null
    enter = null
    down.clear()
  }
  // What answers as the button goes down, like the ground around a sheet.
  const mouseDown = () => {
    began = pointer
  }
  // Only a pointer counts its clicks.
  const click = (e: Event) => {
    // Enter clicks as it goes down, whatever else is held.
    began = (e as MouseEvent).detail > 0 ? pointer : (enter ?? space)
  }
  const listeners = [
    ['pointerdown', pointerDown],
    ['mousedown', mouseDown],
    ['keydown', keyDown],
    ['keyup', keyUp],
    ['blur', blur],
    ['click', click],
  ] as const
  for (const [type, listener] of listeners)
    window.addEventListener(type, listener as EventListener, true)
  return {
    began: () => began ?? performance.now(),
    stop: () => {
      for (const [type, listener] of listeners)
        window.removeEventListener(type, listener as EventListener, true)
    },
  }
}
