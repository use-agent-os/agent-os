import { expect, onTestFinished, vi } from 'vitest'
import { answersReady, HOLD_MS } from '@/lib/answer-press'

/** Never back: what a test did is over when the next one begins. */
let now = Date.now()

/**
 * The clock of a hand that answers (lib/answer-press.ts), for one test. It stands still
 * unless the test moves it, so that a slow machine does not turn a double press into two.
 * After `vi.useFakeTimers()`, which brings a clock of its own.
 */
export function pressClock() {
  now += 10_000
  const spies = [
    vi.spyOn(performance, 'now').mockImplementation(() => now),
    vi.spyOn(Event.prototype, 'timeStamp', 'get').mockImplementation(() => now),
  ]
  onTestFinished(() => spies.forEach((spy) => spy.mockRestore()))
  return {
    pass: (ms: number) => {
      now += ms
    },
    /** The hand rests until every answer takes a press. */
    pause: () => {
      answersReady() // Looks where they stand.
      now += HOLD_MS
      expect(answersReady()).toBe(true)
    },
  }
}
