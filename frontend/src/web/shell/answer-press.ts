// When an answer to a request takes a press. Something that goes away or comes can
// bring "Allow once" under a hand that was busy with something else: the second click
// of a double click on an attachment's X, a tap that was already on its way. So a
// press counts only when both hold:
//
// 1. The hand was not just somewhere else: no other press began less than HOLD_MS
//    before it on anything but this same answer.
// 2. The answer was not just moved under the hand: it stands in the window where it
//    stood HOLD_MS ago.
//
// The second is read off the answers themselves, once in each frame while there are
// any, and again at the press. Nothing has to say what may move them (a card, the
// field, the slash menu, the window, a scroll), so nothing can be forgotten.
//
// A press that does not count is only not taken: the button looks the same, keeps the
// focus and is not announced as disabled.

/** Longer than a double click takes by any system's default. */
export const HOLD_MS = 500

/** Moving less than this is rounding, not moving. */
const STILL_PX = 1

interface Place {
  x: number
  y: number
  width: number
  height: number
  /** Since when it stands there, on the clock of events (`timeStamp`). */
  since: number
}

/** Rows of answers: each child is one. */
const rows = new Set<HTMLElement>()
/** Fields whose Enter answers. */
const fields = new Set<HTMLElement>()
const places = new WeakMap<Element, Place>()
let frame = 0

/** The presses of the last HOLD_MS, on whatever they were. */
let recent: { on: EventTarget | null; at: number }[] = []
/** The last press that counted: a double click on an answer is one press. */
let taken: { on: Element; at: number } | null = null
/** The press on an answer that has not become a click yet. */
let press: { on: Element; by: 'pointer' | 'key'; counts: boolean } | null = null

function look(el: HTMLElement): void {
  const box = el.getBoundingClientRect()
  // On a phone the window itself may be shifted or zoomed.
  const { offsetLeft = 0, offsetTop = 0, scale = 1 } = window.visualViewport ?? {}
  // The middle and the size in the layout: a pressed button shrinks around its middle.
  const x = (box.left + box.width / 2 - offsetLeft) * scale
  const y = (box.top + box.height / 2 - offsetTop) * scale
  const width = el.offsetWidth
  const height = el.offsetHeight
  const was = places.get(el)
  const still =
    was &&
    Math.abs(was.x - x) <= STILL_PX &&
    Math.abs(was.y - y) <= STILL_PX &&
    Math.abs(was.width - width) <= STILL_PX &&
    Math.abs(was.height - height) <= STILL_PX
  // Kept as it is while it is still, so that a slow drift adds up.
  if (!still) places.set(el, { x, y, width, height, since: performance.now() })
}

function lookAtAll(): void {
  for (const row of rows) {
    for (const answer of row.children) if (answer instanceof HTMLElement) look(answer)
  }
  for (const field of fields) look(field)
}

function watchFrames(): void {
  lookAtAll()
  frame = requestAnimationFrame(watchFrames)
}

function counts(el: Element, at: number): boolean {
  lookAtAll()
  const place = places.get(el)
  return (
    place !== undefined &&
    at - place.since >= HOLD_MS &&
    !(taken?.on === el && at - taken.at < HOLD_MS) &&
    recent.every(({ on, at: then }) => at - then >= HOLD_MS || el.contains(on as Node | null))
  )
}

function answerAt(target: EventTarget | null): Element | null {
  if (!(target instanceof Element)) return null
  for (const row of rows) {
    if (row === target || !row.contains(target)) continue
    let el = target
    while (el.parentElement && el.parentElement !== row) el = el.parentElement
    return el
  }
  return null
}

function onPointerDown(e: PointerEvent): void {
  const on = answerAt(e.target)
  press = on && { on, by: 'pointer', counts: counts(on, e.timeStamp) }
  recent = recent.filter(({ at }) => e.timeStamp - at < HOLD_MS)
  recent.push({ on: e.target, at: e.timeStamp })
}

function onKeyDown(e: KeyboardEvent): void {
  if (e.key !== 'Enter' && e.key !== ' ') return
  const on = answerAt(e.target)
  // Space answers when it is let go, so keeping it down is still the one press.
  if (e.repeat && e.key === ' ' && press && press.on === on) return
  press = on && { on, by: 'key', counts: !e.repeat && counts(on, e.timeStamp) }
}

/** Let go on something else: that press will not become a click. */
function onRelease(e: Event): void {
  if (press && !press.on.contains(e.target as Node | null)) press = null
}

function onClick(e: MouseEvent): void {
  const on = answerAt(e.target)
  if (!on) return
  // A click without a press of its own comes from assistive technology or a script.
  const by = e.detail > 0 ? 'pointer' : 'key'
  const began = press?.on === on && press.by === by ? press.counts : true
  press = null
  if (began && counts(on, e.timeStamp)) {
    taken = { on, at: e.timeStamp }
    return
  }
  e.preventDefault()
  e.stopImmediatePropagation()
}

// On the window and in the capture phase: before anything on the page can stop them.
const LISTENERS = [
  ['pointerdown', onPointerDown],
  ['pointerup', onRelease],
  ['keydown', onKeyDown],
  ['keyup', onRelease],
  ['click', onClick],
] as const

function keep(set: Set<HTMLElement>, el: HTMLElement | null) {
  if (!el) return
  if (rows.size + fields.size === 0) {
    for (const [type, listener] of LISTENERS) {
      window.addEventListener(type, listener as EventListener, true)
    }
    frame = requestAnimationFrame(watchFrames)
  }
  set.add(el)
  lookAtAll()
  return () => {
    set.delete(el)
    if (rows.size + fields.size > 0) return
    for (const [type, listener] of LISTENERS) {
      window.removeEventListener(type, listener as EventListener, true)
    }
    cancelAnimationFrame(frame)
    recent = []
    press = null
    taken = null
  }
}

/** The ref of an element whose children are the answers to one request. */
export const answerRow = (el: HTMLElement | null) => keep(rows, el)

/** The ref of a field whose Enter answers (`enterAnswers`). */
export const answerField = (el: HTMLElement | null) => keep(fields, el)

/** Whether this key in an `answerField` answers: Enter, under the same two conditions. */
export function enterAnswers(e: { nativeEvent: KeyboardEvent; currentTarget: Element }): boolean {
  const { key, repeat, timeStamp } = e.nativeEvent
  return key === 'Enter' && !repeat && counts(e.currentTarget, timeStamp)
}

/** Whether every answer there is takes a press now. */
export function answersReady(): boolean {
  const now = performance.now()
  const all = [...[...rows].flatMap((row) => [...row.children]), ...fields]
  return all.every((el) => counts(el, now))
}
