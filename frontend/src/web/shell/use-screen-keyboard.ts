import { useEffect, useState } from 'react'

/** Less than any keyboard, more than a browser's own bars coming and going. */
const CLEARLY_SMALLER_PX = 120
/** A field that lost the focus may hand it to another one; a tap needs the layout to hold still. */
const SETTLE_MS = 300

function takesText(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  if (target instanceof HTMLInputElement) {
    return !/^(button|checkbox|color|file|image|radio|range|reset|submit)$/.test(target.type)
  }
  return target instanceof HTMLTextAreaElement || target.isContentEditable
}

/**
 * Whether the on-screen keyboard is open. No browser says so: a text field has
 * the focus and the visual viewport is clearly smaller than it was without one.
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
    let settling = 0

    const clear = () => {
      root.removeProperty('--shell-height')
      root.removeProperty('--shell-top')
      root.removeProperty('--shell-bottom')
    }
    const measure = (settled = false) => {
      const typing = takesText(document.activeElement)
      if (window.innerWidth !== width || (!typing && !shown)) {
        width = window.innerWidth
        full = window.innerHeight
      }
      // Scaled back: a pinch makes the visual viewport smaller too.
      const seen = viewport.height * viewport.scale
      const smaller = full - seen >= CLEARLY_SMALLER_PX
      const next = smaller && (typing || (shown && !settled))
      if (next && viewport.scale === 1) {
        root.setProperty('--shell-height', `${viewport.height}px`)
        root.setProperty('--shell-top', `${viewport.offsetTop}px`)
        const below = window.innerHeight - viewport.height - viewport.offsetTop
        root.setProperty('--shell-bottom', `${Math.max(0, below)}px`)
      } else if (!next) clear()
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
    return () => {
      window.clearTimeout(settling)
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
