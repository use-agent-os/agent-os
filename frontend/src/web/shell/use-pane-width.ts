import { useSyncExternalStore } from 'react'
import { LIST_PANE_MAX, LIST_PANE_MIN, useShell } from './shell-store'

/** The rail and the gaps around the two panels (shell.css), and the least the page keeps. */
const REST_PX = 86 + 440

function widest(): number {
  return Math.max(LIST_PANE_MIN, Math.min(LIST_PANE_MAX, window.innerWidth - REST_PX))
}

function onResize(notify: () => void): () => void {
  window.addEventListener('resize', notify)
  return () => window.removeEventListener('resize', notify)
}

/**
 * The width the pane is drawn at, and the widest it can be in this window: in a
 * narrow one it gives way before the page does. The remembered width stays.
 */
export function usePaneWidth(): { width: number; max: number } {
  const wanted = useShell((s) => s.paneWidth)
  const max = useSyncExternalStore(onResize, widest)
  return { width: Math.min(wanted, max), max }
}
