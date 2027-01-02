import { overlayDepth } from '@/components/overlay-layer'
import { isField, MEANT_MS, TYPED_ON_MS } from './typed-on'

const isBox = (el: Element) => el.matches('.composer textarea')

/**
 * Where a word is unfinished: the last one typed in a field that is not the chat's box, or
 * the one somebody was about to type in a field that was taken from them. A place and the
 * times of the last letter and of the taking, and nothing of what was typed.
 */
let field: Element | null = null
let typedAt = 0
let takenAt = 0
/** The last press of the owner that led into no field. */
let pressedAt = -Infinity
/** A key with Cmd on its way through the page. Whether it is a shortcut shows once it is taken. */
let shortcut: KeyboardEvent | null = null

/** The owner goes on to something else. */
function done() {
  field = null
  pressedAt = performance.now()
}

/** Bound once, by the shell. */
export function watchTyping(): () => void {
  const onInput = (e: Event) => {
    // A checkbox or a list sends one that is no `InputEvent`.
    if (!(e instanceof InputEvent) || !(e.target instanceof Element)) return
    field = isBox(e.target) ? null : e.target
    typedAt = performance.now()
  }
  const onPointerDown = (e: Event) => {
    // A click in the field that has the focus only moves the caret.
    if (e.target !== document.activeElement || !isField(document.activeElement)) done()
  }
  // The press that led into a field is over. One that takes the focus by itself ends no word.
  const onFocusIn = (e: FocusEvent) => {
    if (!isField(e.target as Element)) return
    if (shortcut?.defaultPrevented) field = null
    pressedAt = -Infinity
    shortcut = null
  }
  // To nobody, and not by a press: the field was switched off or has gone.
  const onFocusOut = (e: FocusEvent) => {
    const el = e.target as Element
    if (e.relatedTarget || !isField(el) || isBox(el)) return
    if (performance.now() - pressedAt < MEANT_MS) return
    field = el
    takenAt = performance.now()
  }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === 'Escape' || e.key === 'Tab') done()
    // Typed on, though the field has gone.
    else if (!isField(document.activeElement)) typedAt = performance.now()
    shortcut = e.metaKey ? e : null
    setTimeout(() => {
      if (shortcut !== e) return
      if (e.defaultPrevented) done()
      shortcut = null
    })
  }
  window.addEventListener('input', onInput, true)
  window.addEventListener('keydown', onKeyDown, true)
  window.addEventListener('pointerdown', onPointerDown, true)
  window.addEventListener('focusin', onFocusIn, true)
  window.addEventListener('focusout', onFocusOut, true)
  return () => {
    done()
    window.removeEventListener('input', onInput, true)
    window.removeEventListener('keydown', onKeyDown, true)
    window.removeEventListener('pointerdown', onPointerDown, true)
    window.removeEventListener('focusin', onFocusIn, true)
    window.removeEventListener('focusout', onFocusOut, true)
  }
}

/**
 * Whether somebody may be typing in another place than *box*: in a dialog, in a field, or in
 * one that was switched off or taken away under the hand, which leaves the focus nowhere. What
 * is typed on there would end in a message.
 */
export function typingElsewhere(box: Element | null): boolean {
  const at = document.activeElement
  if (overlayDepth() > 0 || (at !== box && isField(at))) return true
  // What a shortcut closes offers the focus while the key is still on its way.
  if (shortcut?.defaultPrevented) return false
  return field !== null && performance.now() - Math.max(typedAt, takenAt) < TYPED_ON_MS
}

/** When the owner asked for the chat, and where the focus was. */
export interface Asked {
  at: number
  from: Element | null
}

/** They go on to the chat: a field that goes with this was not taken from them. */
export function ask(): Asked {
  done()
  return { at: performance.now(), from: document.activeElement }
}

/** Whether he still means it, when a chat is there to take it: he has not gone on elsewhere. */
export function stillAsked({ at, from }: Asked): boolean {
  const now = document.activeElement
  return (
    performance.now() - at < TYPED_ON_MS &&
    (now === from || now === document.body) &&
    !(field && typedAt > at)
  )
}
