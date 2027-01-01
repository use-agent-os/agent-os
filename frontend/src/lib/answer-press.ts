// When an answer to a request takes a press. The rule:
//
//   An answer is given only by a press that was meant for it. A press that does not
//   count leaves NOTHING behind: no answer, no focus, no exemption for the next press.
//
// Something that goes away or comes can bring "Allow once" under a hand that was busy
// with something else: the second click of a double click on an attachment's X, a tap
// that was already on its way, the Enter that follows the one that closed a dialog. So
// a press counts only when all of these hold:
//
// 1. The hand paused: HOLD_MS went by since the last press on anything, by pointer or
//    with Enter, Space or Escape. A press that did not count is one too, so a burst
//    ends only with a pause. Typing in the request's own field is not a press.
// 2. The answer stands in the window where it stood HOLD_MS ago.
// 3. For a key: the hand brought the focus there, with Tab after such a pause or with a
//    press that counted. When the focus came by itself (a dialog closed, the window came back, a
//    card was redrawn, a field took it), the first key press after a pause is not taken.
//
// The second is read off the answers themselves, once in each frame while there are
// any, and again at the press; the third off where the focus goes. Nothing has to say
// what may move them, so nothing can be forgotten.
//
// A press that does not count is only not taken: the button looks the same, is not
// announced as disabled, and the focus stays where it was.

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

/** When a press on anything last began or ended. */
let last = -Infinity
/** The press on an answer, or in a field, that has not become a click yet. */
let press: { on: Element; by: 'pointer' | 'key'; counts: boolean } | null = null
/** The answer or field that the hand itself brought the focus to. */
let meant: Element | null = null
/** During a Tab or a press that counted: the focus that moves now is moved by the hand. */
let byHand = false
/** The last Enter or Space, when the hand had paused before it. */
let afterPause: KeyboardEvent | null = null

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

function stands(el: Element, at: number): boolean {
  lookAtAll()
  const place = places.get(el)
  return place !== undefined && at - place.since >= HOLD_MS
}

const paused = (at: number) => at - last >= HOLD_MS

/** Whether a press that begins now finds the hand paused and the answer in its place. */
const counts = (el: Element, at: number) => paused(at) && stands(el, at)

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

const isField = (el: unknown): el is HTMLElement => fields.has(el as HTMLElement)

const watchedAt = (target: EventTarget | null) => (isField(target) ? target : answerAt(target))

/** The browser moves the focus before this event is over. */
function handMovesFocus(): void {
  byHand = true
  setTimeout(() => (byHand = false))
}

function onFocusIn(e: FocusEvent): void {
  meant = byHand ? watchedAt(e.target) : null
}

function onPointerDown(e: PointerEvent): void {
  const on = watchedAt(e.target)
  // Another button of the mouse opens a menu, it does not answer.
  press = on && { on, by: 'pointer', counts: e.button === 0 && counts(on, e.timeStamp) }
  last = e.timeStamp
}

/** After a pointerdown, for a touch only once it was let go. It takes the focus along. */
function onMouseDown(e: MouseEvent): void {
  const on = watchedAt(e.target)
  if (!on) return
  if (press?.on === on ? press.counts : counts(on, e.timeStamp)) {
    meant = on
    handMovesFocus()
  } else if (!isField(on)) e.preventDefault()
}

function onKeyDown(e: KeyboardEvent): void {
  // Right after another press it may be meant for what is going away.
  if (e.key === 'Tab') return paused(e.timeStamp) ? handMovesFocus() : undefined
  const on = watchedAt(e.target)
  if (e.key !== 'Enter' && e.key !== ' ') {
    // Escape takes away what lay over an answer, and someone who types with the focus
    // on an answer means a field.
    if (e.key === 'Escape' || (on && !isField(on) && e.key.length === 1)) last = e.timeStamp
    return
  }
  // Typing: a space between words, the Enter that takes an input method's suggestion.
  if (isField(on) && (e.isComposing || e.key === ' ')) {
    press = null
    return
  }
  // Space answers when it is let go, so keeping it down is still the one press.
  if (e.repeat && e.key === ' ' && press && press.on === on) return
  // Before this press is noted as the last one: who asks for it comes later (`shortcutAnswers`).
  afterPause = !e.repeat && paused(e.timeStamp) ? e : null
  const ready = on !== null && !e.repeat && counts(on, e.timeStamp)
  press = on && { on, by: 'key', counts: ready && meant === on }
  if (ready) meant = on
  last = e.timeStamp
}

/** A letter in a field, or something pasted: the hand is there. */
function onInput(e: Event): void {
  if (isField(e.target) && (e as InputEvent).data !== ' ') meant = e.target
}

/** Not what the hand meant after all, though the focus may have gone there with it. */
function forget(on: Element): void {
  if (meant === on) meant = null
}

function onRelease(e: Event): void {
  if (e.type === 'pointerup') last = e.timeStamp
  // Let go on something else: that press will not become a click.
  if (!press || press.on.contains(e.target as Node | null)) return
  if (press.by === 'pointer') forget(press.on)
  press = null
}

function onClick(e: MouseEvent): void {
  const on = answerAt(e.target)
  const by = e.detail > 0 ? 'pointer' : 'key'
  // A click without a press of its own comes from assistive technology or a script.
  const began = press?.on === on && press?.by === by ? press.counts : paused(e.timeStamp)
  press = null
  if (!on) return
  last = e.timeStamp
  if (began && stands(on, e.timeStamp)) return
  if (by === 'pointer') forget(on)
  e.preventDefault()
  e.stopImmediatePropagation()
}

// On the window and in the capture phase: before anything on the page can stop them.
const LISTENERS = [
  ['pointerdown', onPointerDown],
  ['mousedown', onMouseDown],
  ['pointerup', onRelease],
  ['focusin', onFocusIn],
  ['keydown', onKeyDown],
  ['input', onInput],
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
    last = -Infinity
    press = null
    meant = null
    afterPause = null
  }
}

/** The ref of an element whose children are the answers to one request. */
export const answerRow = (el: HTMLElement | null) => keep(rows, el)

/** The ref of a field whose Enter answers (`enterAnswers`). */
export const answerField = (el: HTMLElement | null) => keep(fields, el)

/** Whether this key in an `answerField` answers: an Enter that counts. */
export function enterAnswers(e: { key: string; currentTarget: Element }): boolean {
  return e.key === 'Enter' && press?.on === e.currentTarget && press.counts
}

/**
 * Whether a shortcut with Enter may give *answer*, with the focus elsewhere: the first two
 * conditions of the rule, of which the third is about the focus. Asked with the event of
 * its `keydown`, in a listener below the window. However it is answered, the shortcut was
 * a press: nothing takes another one until the hand has paused.
 */
export function shortcutAnswers(e: KeyboardEvent, answer: Element): boolean {
  // It is used up: no click comes of it, should the focus have been on an answer.
  press = null
  return e === afterPause && stands(answer, e.timeStamp)
}

/** Whether every answer there is takes a press now. */
export function answersReady(): boolean {
  const now = performance.now()
  const all = [...[...rows].flatMap((row) => [...row.children]), ...fields]
  return all.every((el) => counts(el, now))
}
