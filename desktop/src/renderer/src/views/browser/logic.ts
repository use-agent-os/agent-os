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

/** How far a revealed tab sits from the strip's edge: clear of the 22 px fade's densest part. */
const REVEAL_PAD = 18

/**
 * Scroll a sideways strip so its selected tab (`aria-selected="true"`) is in
 * view. Only the strip moves: `scrollIntoView` would scroll every scrolling
 * ancestor too (the panel, the window).
 */
export function revealSelected(el: HTMLElement): void {
  const tab = el.querySelector<HTMLElement>('[aria-selected="true"]')
  if (!tab) return
  const box = el.getBoundingClientRect()
  const at = tab.getBoundingClientRect()
  if (at.left < box.left + REVEAL_PAD) {
    el.scrollLeft = Math.max(0, el.scrollLeft - (box.left + REVEAL_PAD - at.left))
  } else if (at.right > box.right - REVEAL_PAD) {
    el.scrollLeft += at.right - (box.right - REVEAL_PAD)
  }
}

/**
 * Mark the side of a sideways-scrolling strip that hides content
 * (`data-fade="start|end|both"`), the BOOK's tab-strip recipe. Measured on
 * scroll, when the strip is resized, and when its content changes (tabs
 * added, removed or retitled, which leave the strip's own box as it was).
 * Returns the stop function.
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
  fade()
  el.addEventListener('scroll', fade, { passive: true })
  const sizes = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(fade)
  const observeAll = () => {
    if (!sizes) return
    sizes.observe(el)
    for (const child of el.children) sizes.observe(child)
  }
  observeAll()
  const content =
    typeof MutationObserver === 'undefined'
      ? null
      : new MutationObserver(() => {
          observeAll()
          fade()
        })
  content?.observe(el, { childList: true, subtree: true, characterData: true })
  return () => {
    el.removeEventListener('scroll', fade)
    sizes?.disconnect()
    content?.disconnect()
  }
}
