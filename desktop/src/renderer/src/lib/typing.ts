import { overlayDepth } from '@/components/overlay-layer'
import { isField, TYPED_ON_MS } from './typed-on'

/**
 * Where a word is unfinished, and since when: the last one typed in a field that is not the
 * chat's box. A place and a time, and nothing of what was typed.
 */
let field: Element | null = null
let typedAt = 0

/** Bound once, by the shell. */
export function watchTyping(): () => void {
  const onInput = (e: Event) => {
    // A checkbox or a list sends one that is no `InputEvent`.
    if (!(e instanceof InputEvent) || !(e.target instanceof Element)) return
    field = e.target.matches('.composer textarea') ? null : e.target
    typedAt = performance.now()
  }
  const done = () => {
    field = null
  }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === 'Escape' || e.key === 'Tab') done()
    // Typed on, though the field has gone.
    else if (!isField(document.activeElement)) typedAt = performance.now()
  }
  // After the page: a shortcut that the app took.
  const onShortcut = (e: KeyboardEvent) => {
    if (e.metaKey && e.defaultPrevented) done()
  }
  window.addEventListener('input', onInput, true)
  window.addEventListener('keydown', onKeyDown, true)
  window.addEventListener('keydown', onShortcut)
  window.addEventListener('pointerdown', done, true)
  return () => {
    done()
    window.removeEventListener('input', onInput, true)
    window.removeEventListener('keydown', onKeyDown, true)
    window.removeEventListener('keydown', onShortcut)
    window.removeEventListener('pointerdown', done, true)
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
  return field !== null && performance.now() - typedAt < TYPED_ON_MS
}

/** When the owner asked for the chat, and where the focus was. */
export interface Asked {
  at: number
  from: Element | null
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
