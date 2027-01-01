import { answerRow } from '@/lib/answer-press'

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

/** *button* in its place, and a press on it counts only when it was meant. */
export function asAnswer(button: HTMLButtonElement): HTMLElement {
  const row = document.createElement(TAG)
  row.append(button)
  return row
}

/**
 * For a button of a card that can be pressed again. An answer is a new one then: it has to
 * have stood there, enabled, and the hand brings the focus to it once more.
 */
export function enableAnew(button: HTMLButtonElement): void {
  button.disabled = false
  const row = button.parentElement
  if (!(row instanceof AnswerPress)) return
  const focused = document.activeElement === button
  const anew = button.cloneNode(true) as HTMLButtonElement
  row.replaceWith(asAnswer(anew))
  if (focused) anew.focus()
}
