import { useRef, type KeyboardEvent, type PointerEvent } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webShell'
import { SessionList } from './SessionList'
import { LIST_PANE_MIN, useShell } from './shell-store'
import { usePaneWidth } from './use-pane-width'

/** The pane beside the rail: the list of sessions, resizable. */
export function ListPane() {
  const { width, max } = usePaneWidth()
  const setWidth = useShell((s) => s.setPaneWidth)
  const drag = useRef<{ startX: number; startWidth: number; moved: boolean } | null>(null)

  /** Follows the width that is drawn: a step that changes nothing there stores nothing. */
  const resize = (to: number, persist = true): boolean => {
    const next = Math.min(max, to)
    if (next === Math.min(max, useShell.getState().paneWidth)) return false
    setWidth(next, persist)
    return true
  }

  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    drag.current = { startX: e.clientX, startWidth: width, moved: false }
    e.currentTarget.setPointerCapture?.(e.pointerId)
  }
  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    const from = drag.current
    if (!from) return
    if (resize(from.startWidth + e.clientX - from.startX, false)) from.moved = true
  }
  const onPointerUp = (e: PointerEvent<HTMLDivElement>) => {
    onPointerMove(e)
    if (drag.current?.moved) setWidth(useShell.getState().paneWidth)
    drag.current = null
  }
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const step = e.shiftKey ? 48 : 16
    if (e.key === 'ArrowLeft') resize(width - step)
    else if (e.key === 'ArrowRight') resize(width + step)
    else if (e.key === 'Home') resize(LIST_PANE_MIN)
    else if (e.key === 'End') resize(max)
    else return
    e.preventDefault()
  }

  return (
    <div
      data-testid="list-pane"
      aria-label={t('webShell.listPaneLabel')}
      role="region"
      style={{ width }}
      className="list-pane"
    >
      <SessionList />
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={t('webShell.listPaneResize')}
        aria-valuemin={LIST_PANE_MIN}
        aria-valuemax={max}
        aria-valuenow={width}
        tabIndex={0}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onKeyDown={onKeyDown}
        className="pane-resizer"
      />
    </div>
  )
}
