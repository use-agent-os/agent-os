// Pure helpers for the Browser tab. The state machine itself is shared
// (`@/lib/use-browser-view`); these are the desktop's wording and timekeeping.

/** What the footer says about the picture: being read, failing, or not asked for. */
export type LiveState = 'live' | 'stalled' | 'paused'

/**
 * Live while watched and the last read landed; Not updating while watched
 * and the last read failed; Paused while nobody is looking.
 */
export function liveState(watching: boolean, refreshError: string | null): LiveState {
  if (!watching) return 'paused'
  return refreshError !== null ? 'stalled' : 'live'
}

/** `HH:MM:SS` in local time, 24-hour: when a picture was taken. */
export function clockTime(at: Date): string {
  const two = (n: number) => String(n).padStart(2, '0')
  return `${two(at.getHours())}:${two(at.getMinutes())}:${two(at.getSeconds())}`
}

/** Fill `{name}` placeholders. The value is inserted as is (no `$` patterns). */
export function fill(template: string, values: Record<string, string>): string {
  return template.replace(/\{(\w+)\}/g, (whole, name: string) =>
    name in values ? (values[name] as string) : whole,
  )
}

/** A catalog string cut at its `<code>…</code>` spans, for the view to draw as inline code. */
export type RichPart = { code: boolean; text: string }

export function richParts(text: string): RichPart[] {
  const parts: RichPart[] = []
  const pattern = /<code>(.*?)<\/code>/g
  let last = 0
  for (const match of text.matchAll(pattern)) {
    const at = match.index
    if (at > last) parts.push({ code: false, text: text.slice(last, at) })
    parts.push({ code: true, text: match[1] ?? '' })
    last = at + match[0].length
  }
  if (last < text.length) parts.push({ code: false, text: text.slice(last) })
  return parts
}

/** Where focus goes in the tab strip for a key, or null when the key is not one of ours. */
export function rovingTarget(key: string, from: number, count: number): number | null {
  if (count === 0) return null
  switch (key) {
    case 'ArrowRight':
      return (from + 1) % count
    case 'ArrowLeft':
      return (from - 1 + count) % count
    case 'Home':
      return 0
    case 'End':
      return count - 1
    default:
      return null
  }
}

/**
 * Mark the side of a sideways-scrolling strip that hides content
 * (`data-fade="start|end|both"`), the BOOK's tab-strip recipe, and keep the
 * selected tab in view. Returns the stop function.
 */
export function watchFade(el: HTMLElement): () => void {
  const fade = () => {
    const max = el.scrollWidth - el.clientWidth
    const start = el.scrollLeft > 1
    const end = max > 1 && el.scrollLeft < max - 1
    const side = start && end ? 'both' : start ? 'start' : end ? 'end' : ''
    if (side) el.dataset.fade = side
    else delete el.dataset.fade
  }
  const measure = () => {
    if (el.scrollWidth > el.clientWidth + 1) {
      el.querySelector<HTMLElement>('[aria-selected="true"]')?.scrollIntoView?.({
        block: 'nearest',
        inline: 'nearest',
      })
    }
    fade()
  }
  measure()
  el.addEventListener('scroll', fade, { passive: true })
  const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
  ro?.observe(el)
  return () => {
    el.removeEventListener('scroll', fade)
    ro?.disconnect()
  }
}
