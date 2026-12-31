import type { ChildProcess } from 'node:child_process'

/** How long a pipe that is still open after the child's `exit` is waited for. */
export const OUTPUT_GRACE_MS = 500

/**
 * Await this in a child's `exit` handler before judging what it printed.
 *
 * Node may emit `exit` before the last `data` of stdout and stderr. `close`
 * comes once both have been read to their end, but any process the child left
 * behind holds them open for as long as it lives. So this resolves on `close`,
 * or OUTPUT_GRACE_MS after `exit`, whichever is first. The child is gone by
 * then: clear its time limit before awaiting, or the limit could still fire.
 */
export function outputRead(child: ChildProcess): Promise<void> {
  return new Promise((resolve) => {
    // setImmediate: a loop that was busy for the whole grace runs this timer
    // before it reads the pipes. One pass over them comes first.
    const grace = setTimeout(() => setImmediate(resolve), OUTPUT_GRACE_MS)
    child.once('close', () => {
      clearTimeout(grace)
      resolve()
    })
  })
}
