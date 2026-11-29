/**
 * The workspace panel's one host element (design-ui.md section 9): the header
 * and both tab bodies are rendered into it once, through a portal, and the
 * element is *moved* between the side card and the sheet card. A remount
 * would redraw a PDF from blank and lose every scroll position; a move keeps
 * the DOM, the canvases and React's state, and only scroll offsets need
 * carrying across (an element taken out of the document forgets them).
 */

/** The id the panel answers to (`aria-controls` of every control that opens it). */
export const PANEL_ID = 'workspace-panel'

/** A host for the panel: `display: contents`, so the card lays its children out. */
export function createPanelHost(): HTMLDivElement {
  const host = document.createElement('div')
  host.className = 'wsp-host'
  host.id = PANEL_ID
  return host
}

interface ScrollMark {
  el: Element
  top: number
  left: number
}

/** Every element under `root` that is scrolled away from its origin. */
export function scrollMarks(root: Element): ScrollMark[] {
  const marks: ScrollMark[] = []
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT)
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const el = node as Element
    if (el.scrollTop !== 0 || el.scrollLeft !== 0) {
      marks.push({ el, top: el.scrollTop, left: el.scrollLeft })
    }
  }
  return marks
}

export function restoreScroll(marks: readonly ScrollMark[]): void {
  for (const { el, top, left } of marks) {
    el.scrollTop = top
    el.scrollLeft = left
  }
}

/**
 * Put the host in `card`, keeping scroll offsets and focus. The card it left
 * is marked `data-vacated` (it is closing or collapsing, and is empty now);
 * the card it lands in loses the mark. Returns the control that had focus,
 * so a caller can put it back once something else (the modal shell focuses
 * its first button on mount) has had its turn.
 */
export function claimHost(host: HTMLElement, card: HTMLElement): HTMLElement | null {
  if (host.parentElement === card) return null
  const from = host.parentElement
  const marks = scrollMarks(host)
  const active = document.activeElement
  const focused = active instanceof HTMLElement && host.contains(active) ? active : null
  card.appendChild(host)
  delete card.dataset.vacated
  if (from) from.dataset.vacated = 'true'
  restoreScroll(marks)
  if (focused?.isConnected) focused.focus({ preventScroll: true })
  return focused
}

const FOCUSABLE = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]',
].join(',')

/** What Tab can reach inside `root`, in document order. */
export function tabStops(root: Element): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
    (el) => el.tabIndex >= 0 && !el.closest('[inert], [aria-hidden="true"], [hidden]'),
  )
}

/** `b` comes after `a` in document order (and is not one of its ancestors). */
function follows(a: Node, b: Node): boolean {
  return (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0
}

/**
 * Keep Tab inside `root` (a sheet). Returns true when it moved focus itself.
 * The modal shell has its own trap, but the panel's content is portalled in
 * from elsewhere in the React tree, so the shell never sees its key events.
 *
 * The edge is decided from wherever focus is, not by matching the first or
 * last stop: focus can sit on an element that is not a stop itself (a row of
 * a roving tree the arrow keys moved to, at tabindex -1), and Tab from there
 * must still wrap when no stop follows it.
 */
export function trapTab(root: Element, event: KeyboardEvent): boolean {
  const stops = tabStops(root)
  if (stops.length === 0) return false
  const active = document.activeElement
  const inside = active !== null && root.contains(active)
  if (event.shiftKey) {
    const stopBefore = inside && stops.some((stop) => stop !== active && follows(stop, active))
    if (stopBefore) return false
    stops.at(-1)!.focus()
    return true
  }
  const stopAfter = inside && stops.some((stop) => stop !== active && follows(active, stop))
  if (stopAfter) return false
  stops[0]!.focus()
  return true
}

/** The attributes the shell sets on a card it does not render itself (the modal shell's). */
export function markCard(
  card: HTMLElement,
  marks: { presentation?: 'side' | 'sheet'; swap?: boolean },
): void {
  if (marks.presentation) card.dataset.presentation = marks.presentation
  if (marks.swap === true) card.dataset.swap = 'true'
  else if (marks.swap === false) delete card.dataset.swap
}
