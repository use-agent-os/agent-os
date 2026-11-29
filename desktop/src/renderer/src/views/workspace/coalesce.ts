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
): { call(): void; cancel(): void; flush(): void } {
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
    /** Run a pending run now (its owner is going away): nothing folded in is lost. */
    flush() {
      if (timer === null) return
      clearTimeout(timer)
      run()
    },
  }
}

/**
 * `coalesce` with one window per key: `fn(key)` runs at most once per `ms`
 * for each key, and a run queued for one key stays that key's whatever is
 * called next. The chat keys its write refreshes by the agent that wrote.
 */
export function coalesceByKey(
  fn: (key: string) => void,
  ms: number,
  now: () => number = () => Date.now(),
): { call(key: string): void; flush(): void } {
  const windows = new Map<string, ReturnType<typeof coalesce>>()
  return {
    call(key) {
      let window = windows.get(key)
      if (!window) {
        window = coalesce(() => fn(key), ms, now)
        windows.set(key, window)
      }
      window.call()
    },
    flush() {
      for (const window of windows.values()) window.flush()
    },
  }
}
