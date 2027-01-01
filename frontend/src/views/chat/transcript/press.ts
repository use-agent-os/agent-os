import { HOLD_MS } from '@/lib/answer-press'

/**
 * Which presses count on a trading card's buttons that spend: the first two conditions of
 * `lib/answer-press.ts`. That rule watches rows of answers while they are mounted; a card
 * keeps its buttons, and draws them anew when an answer comes.
 */
export function createPressGuard() {
  let last = -Infinity
  return {
    /** Ask once for every press on the card. It counts when none came in the half second before. */
    counts(): boolean {
      const at = performance.now()
      const paused = at - last >= HOLD_MS
      last = at
      return paused
    },
    /** The buttons can be pressed again, perhaps under a hand that is still pressing. */
    renewed(): void {
      last = performance.now()
    },
  }
}
