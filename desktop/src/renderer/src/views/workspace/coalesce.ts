/**
 * Run `fn` at most once per `ms`: the first call runs at once, calls inside
 * the window are folded into one run at its end. The chat uses it so a burst
 * of the agent's writes refreshes Files once, and the last write is never
 * missed.
 */
export function coalesce(
  fn: () => void,
  ms: number,
  now: () => number = () => Date.now(),
): { call(): void; cancel(): void } {
  let last = Number.NEGATIVE_INFINITY
  let timer: ReturnType<typeof setTimeout> | null = null
  const run = () => {
    timer = null
    last = now()
    fn()
  }
  return {
    call() {
      if (timer !== null) return
      const wait = last + ms - now()
      if (wait <= 0) run()
      else timer = setTimeout(run, wait)
    },
    cancel() {
      if (timer !== null) clearTimeout(timer)
      timer = null
    },
  }
}
