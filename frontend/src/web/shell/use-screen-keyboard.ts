import { useEffect, useState } from 'react'

/** Less than any keyboard, more than a browser's own bars coming and going. */
const CLEARLY_SMALLER_PX = 120
/** A field that lost the focus may hand it to another one; a tap needs the layout to hold still. */
const SETTLE_MS = 300
/** What stays between a field and the edge it is brought away from. */
const REVEAL_PX = 12

function takesText(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  if (target instanceof HTMLInputElement) {
    return !/^(button|checkbox|color|file|image|radio|range|reset|submit)$/.test(target.type)
  }
  return target instanceof HTMLTextAreaElement || target.isContentEditable
}

/**
 * Brings the field into what is left of the boxes it scrolls in. Not
 * `scrollIntoView`: that would pan the page as well, which moves the shell.
 */
function reveal(field: Element | null): void {
  for (let box = field?.parentElement; field && box; box = box.parentElement) {
    if (box.scrollHeight <= box.clientHeight) continue
    if (!/auto|scroll/.test(getComputedStyle(box).overflowY)) continue
    const { top, bottom } = field.getBoundingClientRect()
    const seen = box.getBoundingClientRect()
    // Higher than the box: bringing its foot in could push the tapped line out.
    if (bottom - top > seen.height - 2 * REVEAL_PX) continue
    if (bottom > seen.bottom - REVEAL_PX) box.scrollTop += bottom - seen.bottom + REVEAL_PX
    else if (top < seen.top + REVEAL_PX) box.scrollTop -= seen.top + REVEAL_PX - top
  }
}

/**
 * Whether the on-screen keyboard is open. No browser says so. While a text field
 * has the focus, one of two things tells:
 * - the visual viewport is clearly lower than the window: iOS, and Android as it
 *   comes. Nothing else does that; a pinch is taken out by its scale;
 * - the window itself got clearly lower, with the same width, on a device used
 *   with the finger: Android with `interactive-widget=resizes-content`, and older
 *   browsers. With a mouse that is somebody making the window lower.
 *
 * While it is open the shell takes exactly the part that can be seen (shell.css
 * `--shell-height`, `--shell-top`), so what sits at its foot sits on the keyboard.
 */
export function useScreenKeyboard(enabled: boolean): boolean {
  const [open, setOpen] = useState(false)

  useEffect(() => {
    const viewport = window.visualViewport
    if (!enabled || !viewport) return
    const root = document.documentElement.style
    let width = window.innerWidth
    let full = window.innerHeight
    let shown = false
    let height = 0
    let settling = 0
    let revealing = 0

    const clear = () => {
      root.removeProperty('--shell-height')
      root.removeProperty('--shell-top')
      root.removeProperty('--shell-bottom')
    }
    const measure = (settled = false) => {
      const typing = takesText(document.activeElement)
      // The window without a keyboard: as it is, unless it may be one that made it lower.
      if (window.innerWidth !== width || window.innerHeight > full || (!typing && !shown)) {
        width = window.innerWidth
        full = window.innerHeight
      }
      const seen = viewport.height * viewport.scale
      const finger = window.matchMedia('(pointer: coarse)').matches
      const smaller = (finger ? full : window.innerHeight) - seen >= CLEARLY_SMALLER_PX
      const next = smaller && (typing || (shown && !settled))
      if (next && viewport.scale === 1) {
        root.setProperty('--shell-height', `${viewport.height}px`)
        root.setProperty('--shell-top', `${viewport.offsetTop}px`)
        const below = window.innerHeight - viewport.height - viewport.offsetTop
        root.setProperty('--shell-bottom', `${Math.max(0, below)}px`)
        if (typing && viewport.height !== height) {
          height = viewport.height
          cancelAnimationFrame(revealing)
          revealing = requestAnimationFrame(() => reveal(document.activeElement))
        }
      } else if (!next) {
        clear()
        height = 0
        // Without the focus in a field a lower window is just that, also for the next field.
        if (settled && !typing) full = window.innerHeight
      }
      if (next === shown) return
      shown = next
      setOpen(next)
    }
    const onViewport = () => measure()
    const onFocusOut = () => {
      window.clearTimeout(settling)
      settling = window.setTimeout(() => measure(true), SETTLE_MS)
    }
    viewport.addEventListener('resize', onViewport)
    viewport.addEventListener('scroll', onViewport)
    document.addEventListener('focusin', onViewport)
    document.addEventListener('focusout', onFocusOut)
    // A phone turned upright may come here with its keyboard open.
    measure()
    return () => {
      window.clearTimeout(settling)
      cancelAnimationFrame(revealing)
      viewport.removeEventListener('resize', onViewport)
      viewport.removeEventListener('scroll', onViewport)
      document.removeEventListener('focusin', onViewport)
      document.removeEventListener('focusout', onFocusOut)
      clear()
      setOpen(false)
    }
  }, [enabled])

  return open
}
