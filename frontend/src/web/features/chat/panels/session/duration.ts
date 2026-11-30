// How long a subagent ran, in the compact form a row has room for:
// `48s`, `2m 13s`, `1h 04m`, `2d 03h`. Whole seconds, rounded down, so a
// ticking value never runs ahead of the clock.

const MINUTE = 60
const HOUR = 60 * MINUTE
const DAY = 24 * HOUR

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

/** A duration in ms as `48s`, `2m 13s`, `1h 04m` or `2d 03h`; negative reads as 0s. */
export function formatDuration(ms: number): string {
  const total = Number.isFinite(ms) ? Math.max(0, Math.floor(ms / 1000)) : 0
  if (total < MINUTE) return `${total}s`
  if (total < HOUR) return `${Math.floor(total / MINUTE)}m ${pad(total % MINUTE)}s`
  if (total < DAY)
    return `${Math.floor(total / HOUR)}h ${pad(Math.floor((total % HOUR) / MINUTE))}m`
  return `${Math.floor(total / DAY)}d ${pad(Math.floor((total % DAY) / HOUR))}h`
}
