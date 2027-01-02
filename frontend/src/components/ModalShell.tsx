import { useEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import { motion, useReducedMotion } from 'motion/react'
import { SUBTLE_SPRING, overlayVariants, panelVariants } from '@/lib/motion'
import { useOverlayLayer } from '@/components/overlay-layer'

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(',')

/**
 * Where focus goes when a dialog closes with focus lost and its trigger gone
 * (the trigger lived in content that left while the dialog was up). An app
 * registers its usual place once, at startup: the desktop's chat composer.
 * Unset, focus is left where the browser puts it.
 */
let focusFallback: (() => void) | null = null

export function setModalFocusFallback(fallback: (() => void) | null): void {
  focusFallback = fallback
}

function focusableElements(panel: HTMLElement): HTMLElement[] {
  return Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (element) => !element.closest('[inert], [aria-hidden="true"]'),
  )
}

/** `b` comes after `a` in document order (and is not one of its ancestors). */
function follows(a: Node, b: Node): boolean {
  return (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0
}

// Shared modal shell for the tokenized dialogs across the agents / sessions /
// skills views. Superset of the three previously-duplicated inline shells:
//   - role: 'dialog' | 'alertdialog' (destructive confirms use alertdialog)
//   - aria-labelledby / optional aria-describedby
//   - focus the first focusable control, contain Tab, and restore the trigger
//   - Escape closes (stopPropagation so a nested confirm doesn't also bubble up)
//   - backdrop mousedown closes (only when the press starts on the overlay)
// Each view keeps its own scoped CSS by passing overlayClassName + className
// (e.g. ag-modal / sess-modal / sk-modal), so the extraction is behavior-only.
//
// Motion (purely additive, "Subtle" tier): the overlay fades and the panel
// scales/opacity 0.97→1 on enter, reversing on exit. Exit is only played when
// the call site wraps this shell in `<AnimatePresence>` (each dialog does). All
// of the above behavior is untouched, and reduced-motion viewers get instant
// mount/unmount with no transition.
export function ModalShell({
  role,
  labelledBy,
  describedBy,
  onClose,
  dismissible = true,
  overlayClassName,
  className,
  children,
}: {
  role: 'dialog' | 'alertdialog'
  labelledBy: string
  describedBy?: string
  onClose: () => void
  dismissible?: boolean
  overlayClassName: string
  className?: string
  children: React.ReactNode
}) {
  const panelRef = useRef<HTMLDivElement>(null)
  const reduce = useReducedMotion()

  // Every tokenised dialog goes through this shell, so registering here is what
  // lets document-level key handlers ask "is a dialog up?" without maintaining
  // a selector list of every dialog in the app.
  useOverlayLayer()

  useEffect(() => {
    // `body` is nobody: then the fallback is asked as for an opener that is gone.
    const opener = document.activeElement
    const previousFocus = opener instanceof HTMLElement && opener !== document.body ? opener : null
    const panel = panelRef.current
    const first = panel ? focusableElements(panel)[0] : undefined
    ;(first ?? panel)?.focus()
    return () => {
      // Back to the trigger only when focus is still in the dialog or was
      // lost with it. Focus something else took on purpose while the dialog
      // was leaving (its content moved elsewhere, another view opened) stays.
      const active = document.activeElement
      const lost = !active || active === document.body || (panel?.contains(active) ?? false)
      if (!lost) return
      if (previousFocus?.isConnected) previousFocus.focus()
      else focusFallback?.()
    }
  }, [])

  // Reduced-motion (and the jsdom test env, which reports reduced-motion): no
  // transition on either element, so mount/unmount is instant.
  const overlayMotion = reduce
    ? { transition: { duration: 0 } }
    : { variants: overlayVariants, transition: { duration: 0.18 } }
  const panelMotion = reduce
    ? { transition: { duration: 0 } }
    : { variants: panelVariants, transition: SUBTLE_SPRING }

  // Render into document.body via a portal so the fixed overlay is anchored to
  // the viewport, NOT to whatever transformed ancestor it happens to sit under
  // (a `transform` on any ancestor — e.g. the view-enter animation on
  // .view-container — becomes the containing block for `position: fixed`,
  // which would shrink the overlay and knock the dialog off-center).
  return createPortal(
    <motion.div
      className={overlayClassName}
      initial="initial"
      animate="animate"
      exit="exit"
      {...overlayMotion}
      onMouseDown={(e) => {
        if (dismissible && e.target === e.currentTarget) onClose()
      }}
    >
      <motion.div
        ref={panelRef}
        className={className}
        role={role}
        aria-modal="true"
        aria-labelledby={labelledBy}
        aria-describedby={describedBy}
        tabIndex={-1}
        initial="initial"
        animate="animate"
        exit="exit"
        {...panelMotion}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.stopPropagation()
            if (dismissible) onClose()
            return
          }
          if (e.key === 'Tab') {
            // Portalled children still bubble through their React owner tree.
            // A nested ModalShell therefore has to claim Tab before the outer
            // trap sees it, otherwise Shift+Tab can move focus behind the
            // topmost confirmation dialog.
            e.stopPropagation()
            const panel = panelRef.current
            if (!panel) return
            const focusable = focusableElements(panel)
            if (focusable.length === 0) {
              e.preventDefault()
              panel.focus()
              return
            }
            // The edge is decided from wherever focus is: it can sit on an
            // element that is not a stop itself (a roving row at tabindex
            // -1), and Tab from there must still wrap when no stop follows.
            const active = document.activeElement
            const inside = active !== null && panel.contains(active)
            const others = focusable.filter((element) => element !== active)
            if (e.shiftKey) {
              if (!inside || !others.some((element) => follows(element, active))) {
                e.preventDefault()
                focusable.at(-1)!.focus()
              }
            } else if (!inside || !others.some((element) => follows(active, element))) {
              e.preventDefault()
              focusable[0]!.focus()
            }
          }
        }}
      >
        {children}
      </motion.div>
    </motion.div>,
    document.body,
  )
}
