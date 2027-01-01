import { answerRow, HOLD_MS } from '@/lib/answer-press'

const TAG = 'answer-press'

/**
 * A button of a card that spends at once, under the rule of `lib/answer-press.ts`. A card
 * is drawn without React and goes with the transcript, so the element itself says when it
 * is in the page and when it is gone.
 */
class AnswerPress extends HTMLElement {
  #forget: (() => void) | undefined

  connectedCallback(): void {
    this.style.display = 'contents'
    this.#forget = answerRow(this)
  }

  disconnectedCallback(): void {
    this.#forget?.()
  }
}
if (!customElements.get(TAG)) customElements.define(TAG, AnswerPress)

/** When the press that is going on began. A click without one comes from assistive technology. */
const beganAt = new WeakMap<Element, number>()

/** *button* in its place, and a press on it counts only when it was meant. */
export function asAnswer(button: HTMLButtonElement): HTMLElement {
  const down = (e: PointerEvent | KeyboardEvent) => {
    if ('key' in e && (e.repeat || (e.key !== 'Enter' && e.key !== ' '))) return
    beganAt.set(button, e.timeStamp)
  }
  // Its click comes right after.
  const up = () => setTimeout(() => beganAt.delete(button))
  button.addEventListener('pointerdown', down)
  button.addEventListener('keydown', down)
  button.addEventListener('pointerup', up)
  button.addEventListener('keyup', up)
  const row = document.createElement(TAG)
  row.append(button)
  return row
}

/** Since when a button that was disabled can be pressed again. */
const enabledAt = new WeakMap<Element, number>()

/** The button stays the same one, so that the next Tab goes on from it. */
export function enable(button: HTMLButtonElement): void {
  if (!button.disabled) return
  button.disabled = false
  enabledAt.set(button, performance.now())
}

/** Whether *button* could be pressed for as long as an answer has to stand when its press began. */
export function stoodEnabled(button: Element): boolean {
  const began = beganAt.get(button) ?? performance.now()
  return began - (enabledAt.get(button) ?? -Infinity) >= HOLD_MS
}
