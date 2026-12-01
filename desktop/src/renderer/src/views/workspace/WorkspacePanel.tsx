import './workspace-panel.css'
import { AnimatePresence, useIsPresent } from 'motion/react'
import {
  FolderOpen,
  Globe,
  ListTree,
  Maximize2,
  Minimize2,
  PanelRight,
  X,
  type LucideIcon,
} from 'lucide-react'
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react'
import { createPortal } from 'react-dom'
import { useLocation } from 'react-router'
import { formatCombo, useKeyboardShortcut } from '@/components/KeyboardShortcuts'
import { ModalShell, setModalFocusFallback } from '@/components/ModalShell'
import { Button } from '~/components/ui/button'
import { t, type MessageKey } from '~/i18n'
import { useUi } from '~/stores/ui'
import { selectLayout, useWorkspacePanel, type WorkspaceTab } from '~/stores/workspace-panel'
import { BrowserView } from '~/views/browser/BrowserView'
import { FilesView } from '~/views/files/FilesView'
import { SessionView } from '~/views/session/SessionView'
import { isDockRoute } from './dock-route'
import { claimHost, createPanelHost, markCard, PANEL_ID, trapTab } from './host'
import {
  PANEL_MAX,
  PANEL_MIN,
  PANEL_STEP,
  PANEL_STEP_LARGE,
  resizedWidth,
  steppedWidth,
  widestPanel,
  type SheetReason,
} from './layout'
import { IconButton } from './parts'

/**
 * The workspace panel's shell (design.md D1–D3, design-ui.md sections 3, 9
 * and 10): one header and the tab bodies, rendered once into one host
 * element that moves between two cards.
 *
 * - `WorkspacePanelHost` (AppShell) owns the content and the sheet card.
 * - `WorkspaceSide` (the Chat-mode session route) owns the side column, its
 *   separator and its card, and publishes the frame's width so the layout
 *   can decide between the two.
 *
 * Whichever card the layout picks claims the host in a layout effect, before
 * paint: a change of presentation never remounts the tabs, never shows a
 * blank frame, and keeps scroll positions and drawn PDFs.
 */

/** The shortcuts (design.md D3). */
export const PANEL_COMBO = 'mod+\\'
export const FILES_COMBO = 'mod+shift+f'
export const BROWSER_COMBO = 'mod+shift+b'

/** How long the side column takes to open and to close (workspace-panel.css). */
const OPEN_MS = 240
const CLOSE_MS = 180
/** The content stays mounted this long after a close, so it leaves with its card. */
const LINGER_MS = 400
/** How long the arrival edge and the sheet's swap override last. */
const ARRIVE_MS = 560
const SWAP_MS = 400

const TABS: readonly {
  id: WorkspaceTab
  icon: LucideIcon
  /** The segment's word. */
  label: MessageKey
  /** What the tab shows of the agent, after its id in the scope. */
  scope: MessageKey
}[] = [
  { id: 'files', icon: FolderOpen, label: 'workspace.tab.files', scope: 'workspace.scope.files' },
  {
    id: 'browser',
    icon: Globe,
    label: 'workspace.tab.browser',
    scope: 'workspace.scope.browser',
  },
  {
    id: 'session',
    icon: ListTree,
    label: 'workspace.tab.session',
    scope: 'workspace.scope.session',
  },
]

let sharedHost: HTMLDivElement | null = null

/** The one host element; created on first use and kept for the life of the window. */
export function panelHost(): HTMLDivElement {
  if (!sharedHost) sharedHost = createPanelHost()
  return sharedHost
}

/** Whether the tab is the selected tab of an open panel: the `active` a view is given. */
function tabActive(open: boolean, tab: WorkspaceTab, selected: WorkspaceTab): boolean {
  return open && tab === selected
}

/* ── The content and the sheet (AppShell) ─────────────────────────────────── */

/**
 * Mounted once, in the shell. Renders the header and the tab bodies into
 * the host while the panel is open (and for a moment after, so the content
 * leaves with its card), and the sheet card while the panel is presented as
 * a sheet.
 */
export function WorkspacePanelHost() {
  const host = panelHost()
  const open = useWorkspacePanel((s) => s.open)
  const layoutPresentation = useWorkspacePanel((s) => selectLayout(s).presentation)
  const reason = useWorkspacePanel((s) => selectLayout(s).reason)
  // On a Chat-mode session route the frame is measured once it has mounted
  // (before paint). Until then the panel is not a sheet: a sheet put up and
  // taken down again in the same moment would play its exit over the chat.
  const { pathname } = useLocation()
  const measuring = useWorkspacePanel((s) => s.dockFrame === null) && isDockRoute(pathname)
  const presentation = measuring ? 'side' : layoutPresentation

  // Open: mount now. Closed: keep the content until its card is gone.
  const [mounted, setMounted] = useState(open)
  if (open && !mounted) setMounted(true)
  useEffect(() => {
    if (open || !mounted) return
    const id = window.setTimeout(() => setMounted(false), LINGER_MS)
    return () => window.clearTimeout(id)
  }, [open, mounted])

  // What was on screen before this render: a sheet that replaces a side
  // panel is a change of place, not an arrival (no fade, no scale).
  const showing = open ? presentation : null
  const [shown, setShown] = useState(showing)
  const [swap, setSwap] = useState(false)
  if (shown !== showing) {
    setShown(showing)
    setSwap(shown === 'side' && showing === 'sheet')
  }

  useWorkspaceKeys(host)
  useModalFocusFallback()

  // The one-sheet rule from this side: Jobs, Skills and Settings close a
  // sheet-presented panel as they open, but a panel beside the chat can turn
  // into a sheet while one of them is up (the frame narrows, the route
  // leaves Chat mode). Then the sheet the user opened last stays, and the
  // panel closes as if that sheet had been opened over it. It is never drawn
  // over the other sheet, not even for the frame before it goes.
  const otherSheet = useUi((s) => s.jobsOpen || s.skillsOpen || s.settingsOpen)
  const clash = open && presentation === 'sheet' && otherSheet
  useLayoutEffect(() => {
    if (clash) useWorkspacePanel.getState().dismiss()
  }, [clash])

  const sheet = open && presentation === 'sheet' && !otherSheet
  return (
    <>
      {/* The portal is always there, so the host has React's listeners
          before the panel's own (Escape must see a field's undo first). */}
      {createPortal(
        mounted ? <PanelContent presentation={presentation} reason={reason} /> : null,
        host,
      )}
      <AnimatePresence>
        {sheet ? <SheetCard key="wsp-sheet" host={host} swap={swap} /> : null}
      </AnimatePresence>
    </>
  )
}

/**
 * The app's place for focus that has nowhere to go: the chat composer. A
 * sheet opened over a sheet-presented panel (Jobs, Skills, Settings) takes
 * the panel down with it (the one-sheet rule), and with it the control the
 * sheet would hand focus back to on close. The shell owns this, as the one
 * component that closes sheets out from under each other.
 */
function useModalFocusFallback() {
  useEffect(() => {
    setModalFocusFallback(() => useUi.getState().requestComposerFocus())
    return () => setModalFocusFallback(null)
  }, [])
}

/** The sheet card: the modal shell, with the host moved into it. */
function SheetCard({ host, swap }: { host: HTMLElement; swap: boolean }) {
  const marker = useRef<HTMLSpanElement>(null)
  const present = useIsPresent()
  const close = useWorkspacePanel((s) => s.close)
  const [swapIn] = useState(swap)
  // The control that had focus when the host moved in, until it has it back.
  // Kept outside the effect: a cleanup (StrictMode runs every effect twice,
  // a re-render runs this one again) cancels the tick but not the debt, and
  // the host is already here the second time, so the move reports nothing.
  const refocus = useRef<HTMLElement | null>(null)

  useLayoutEffect(() => {
    const card = marker.current?.parentElement
    if (!card || !present) return
    markCard(card, { presentation: 'sheet' })
    const focused = claimHost(host, card)
    if (focused) refocus.current = focused
    // The shell focuses its first button once mounted; a control that had
    // focus before the move gets it back after that.
    const target = refocus.current
    if (!target) return
    const id = window.setTimeout(() => {
      refocus.current = null
      if (target.isConnected) target.focus({ preventScroll: true })
    }, 0)
    return () => window.clearTimeout(id)
  })
  // Side to sheet: the card is at full strength on its first frame; only the
  // scrim fades in. Cleared afterwards, so a later close plays the shell's exit.
  useLayoutEffect(() => {
    const card = marker.current?.parentElement
    if (!card || !swapIn) return
    markCard(card, { swap: true })
    const id = window.setTimeout(() => markCard(card, { swap: false }), SWAP_MS)
    return () => window.clearTimeout(id)
  }, [swapIn])

  return (
    <ModalShell
      role="dialog"
      labelledBy="wsp-title"
      overlayClassName="wsp-sheet__overlay"
      className="wsp"
      onClose={close}
    >
      <span hidden ref={marker} />
    </ModalShell>
  )
}

/**
 * Escape and Tab inside the panel. The content is portalled into the host
 * from the shell, so the modal shell's handlers are not on the content's
 * React path; the key still reaches the shell once it bubbles out of the
 * host into the sheet's DOM, so the panel stops the Escape it handles. The
 * panel handles them on the host element itself,
 * never on the document: after the content's own handlers, which run first
 * on the same element, and only when none of them took the key. A field
 * with something to undo (the address, the filter) takes Escape by
 * stopping it or calling `preventDefault`.
 */
function useWorkspaceKeys(host: HTMLElement) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // `cancelBubble` reads back a stopPropagation() made on this element.
      if (e.defaultPrevented || e.cancelBubble) return
      const state = useWorkspacePanel.getState()
      if (!state.open) return
      const layout = selectLayout(state)
      const sheet = layout.presentation === 'sheet'
      if (e.key === 'Escape') {
        e.preventDefault()
        // Ours: the sheet's modal shell must not see it as well (it would
        // close a sheet this handler just docked).
        e.stopPropagation()
        // A sheet the user asked for (Expand) docks back beside the chat,
        // focus moving with the content; a sheet that is one because there
        // is no room or no chat closes. Beside the chat the panel stays and
        // the composer takes focus, so Escape never strands the user there.
        if (layout.reason === 'expanded') state.setExpanded(false)
        else if (sheet) state.close()
        else useUi.getState().requestComposerFocus()
        return
      }
      if (e.key === 'Tab' && sheet && host.parentElement) {
        if (trapTab(host.parentElement, e)) e.preventDefault()
      }
    }
    host.addEventListener('keydown', onKey)
    return () => host.removeEventListener('keydown', onKey)
  }, [host])
}

/* ── Header and tab bodies ────────────────────────────────────────────────── */

function PanelContent({
  presentation,
  reason,
}: {
  presentation: 'side' | 'sheet'
  reason: SheetReason | null
}) {
  const open = useWorkspacePanel((s) => s.open)
  const tab = useWorkspacePanel((s) => s.tab)
  const sessionKey = useWorkspacePanel((s) => s.sessionKey)
  const agentId = useWorkspacePanel((s) => s.agentId)
  const reveal = useWorkspacePanel((s) => s.reveal)
  const focusRequest = useWorkspacePanel((s) => s.focusRequest)
  const tabRefs = useRef<Partial<Record<WorkspaceTab, HTMLButtonElement | null>>>({})

  // A deliberate open puts focus on the selected tab's button. After the
  // modal shell's own focus-on-mount (it picks the first button, which is
  // Files even when Browser is selected), hence the tick.
  const handled = useRef<number | null>(null)
  useEffect(() => {
    if (!focusRequest || focusRequest.target !== 'tab') return
    if (handled.current === focusRequest.nonce) return
    const id = window.setTimeout(() => {
      handled.current = focusRequest.nonce
      tabRefs.current[useWorkspacePanel.getState().tab]?.focus({ preventScroll: true })
    }, 0)
    return () => window.clearTimeout(id)
  }, [focusRequest])

  return (
    <>
      <PanelHeader
        presentation={presentation}
        reason={reason}
        tab={tab}
        agentId={agentId}
        bound={sessionKey !== null}
        tabRefs={tabRefs}
      />
      <div className="wsp-body">
        <Pane tab="files" selected={tab}>
          <FilesView
            sessionKey={sessionKey}
            agentId={agentId}
            active={tabActive(open, 'files', tab)}
            reveal={reveal}
          />
        </Pane>
        <Pane tab="browser" selected={tab}>
          <BrowserView sessionKey={sessionKey} active={tabActive(open, 'browser', tab)} />
        </Pane>
        <Pane tab="session" selected={tab}>
          <SessionView sessionKey={sessionKey} active={tabActive(open, 'session', tab)} />
        </Pane>
      </div>
    </>
  )
}

/** One tab body. The hidden one keeps its box (scroll, canvases) but is inert. */
function Pane({
  tab,
  selected,
  children,
}: {
  tab: WorkspaceTab
  selected: WorkspaceTab
  children: React.ReactNode
}) {
  const hidden = tab !== selected
  return (
    <div
      className="wsp-pane"
      id={`wsp-pane-${tab}`}
      role="tabpanel"
      aria-labelledby={`wsp-tab-${tab}`}
      aria-hidden={hidden}
      inert={hidden}
    >
      {children}
    </div>
  )
}

function PanelHeader({
  presentation,
  reason,
  tab,
  agentId,
  bound,
  tabRefs,
}: {
  presentation: 'side' | 'sheet'
  reason: SheetReason | null
  tab: WorkspaceTab
  agentId: string
  bound: boolean
  tabRefs: React.RefObject<Partial<Record<WorkspaceTab, HTMLButtonElement | null>>>
}) {
  const selectTab = useWorkspacePanel((s) => s.selectTab)
  const setExpanded = useWorkspacePanel((s) => s.setExpanded)
  const close = useWorkspacePanel((s) => s.close)

  // Selection follows focus: switching is free (every body is mounted).
  const onTabKey = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    const order = TABS.map((x) => x.id)
    const at = order.indexOf(tab)
    let to: WorkspaceTab | null = null
    if (e.key === 'ArrowRight') to = order[(at + 1) % order.length]!
    else if (e.key === 'ArrowLeft') to = order[(at - 1 + order.length) % order.length]!
    else if (e.key === 'Home') to = order[0]!
    else if (e.key === 'End') to = order.at(-1)!
    if (!to) return
    e.preventDefault()
    selectTab(to)
    tabRefs.current[to]?.focus()
  }

  const scopeTitle = bound
    ? t('workspace.scope.title').replace('{agent}', agentId)
    : t('workspace.scope.unbound')
  const what = t(TABS.find((x) => x.id === tab)!.scope)

  return (
    <header className="wsp-head">
      <h2 className="sr-only" id="wsp-title">
        {t('workspace.title')}
      </h2>
      <div
        className="mac-segmented wsp-tabs"
        role="tablist"
        aria-label={t('workspace.region')}
        onKeyDown={onTabKey}
      >
        {TABS.map(({ id, icon: Icon, label }) => {
          const selected = id === tab
          return (
            <button
              key={id}
              ref={(el) => {
                tabRefs.current[id] = el
              }}
              type="button"
              role="tab"
              id={`wsp-tab-${id}`}
              className="mac-segment app-no-drag"
              aria-selected={selected}
              aria-controls={`wsp-pane-${id}`}
              tabIndex={selected ? 0 : -1}
              onClick={() => selectTab(id)}
            >
              <Icon size={14} strokeWidth={1.75} aria-hidden />
              <span>{t(label)}</span>
            </button>
          )
        })}
      </div>
      <div className="wsp-scope" title={scopeTitle}>
        <span className="wsp-scope__mark" aria-hidden="true" />
        <span className="wsp-scope__id">{agentId}</span>
        <span className="wsp-scope__what">{what}</span>
      </div>
      <div className="wsp-head__actions">
        <PlaceControl presentation={presentation} reason={reason} onExpand={setExpanded} />
        <IconButton icon={X} label={t('workspace.close')} onClick={close} />
      </div>
    </header>
  )
}

/**
 * Expand over the window, or dock beside the chat: one button in one slot,
 * so focus stays on it across the move. A sheet that cannot dock (no room,
 * no chat) keeps the control, off, with the reason as its tooltip.
 */
function PlaceControl({
  presentation,
  reason,
  onExpand,
}: {
  presentation: 'side' | 'sheet'
  reason: SheetReason | null
  onExpand: (expanded: boolean) => void
}) {
  if (presentation === 'side') {
    return (
      <IconButton icon={Maximize2} label={t('workspace.expand')} onClick={() => onExpand(true)} />
    )
  }
  const offReason =
    reason === 'no-room'
      ? t('workspace.dock.noRoom')
      : reason === 'no-chat'
        ? t('workspace.dock.noChat')
        : undefined
  return (
    <IconButton
      icon={Minimize2}
      label={t('workspace.dock')}
      offReason={offReason}
      onClick={() => onExpand(false)}
    />
  )
}

/* ── The side column (the Chat-mode session route) ────────────────────────── */

type SidePhase = 'gone' | 'entering' | 'open' | 'closing'

/**
 * A callback ref for the frame the panel shares with the chat (the Chat-mode
 * `.mode-body`): its width goes to the store while `enabled`, so the layout
 * can decide side or sheet. Measured before paint, so a panel never shows on
 * the wrong side of the threshold for a frame.
 */
export function useWorkspaceDockSite(enabled: boolean): (el: HTMLElement | null) => void {
  const [el, setEl] = useState<HTMLElement | null>(null)
  const setDockFrame = useWorkspacePanel((s) => s.setDockFrame)
  useLayoutEffect(() => {
    if (!enabled || !el) return
    setDockFrame(Math.round(el.getBoundingClientRect().width))
    const ro =
      typeof ResizeObserver === 'undefined'
        ? null
        : new ResizeObserver((entries) => {
            const width = entries[0]?.contentRect.width
            if (width !== undefined) setDockFrame(Math.round(width))
          })
    ro?.observe(el)
    return () => {
      ro?.disconnect()
      setDockFrame(null)
    }
  }, [enabled, el, setDockFrame])
  return setEl
}

/**
 * The separator and the column beside the chat. Rendered by the session
 * route in Chat mode, after the chat; holds nothing of its own: the card
 * claims the host while the panel is presented beside the chat.
 */
export function WorkspaceSide() {
  const host = panelHost()
  const open = useWorkspacePanel((s) => s.open)
  const presentation = useWorkspacePanel((s) => selectLayout(s).presentation)
  const layoutWidth = useWorkspacePanel((s) => selectLayout(s).width)
  const measured = useWorkspacePanel((s) => s.dockFrame !== null)
  const focusNonce = useWorkspacePanel((s) => s.focusRequest?.nonce ?? null)
  const want = open && measured && presentation === 'side'

  // The width the column shows: the layout's while beside the chat, the last
  // one while it closes (the layout has none once it is a sheet).
  const [lastWidth, setLastWidth] = useState(layoutWidth ?? PANEL_MIN)
  if (layoutWidth !== null && layoutWidth !== lastWidth) setLastWidth(layoutWidth)
  const width = layoutWidth ?? lastWidth

  // Mounted open when the route mounts with the panel already open (a
  // relaunch, a navigation): nothing to animate, the whole view is new. The
  // frame is measured just after mount, before paint, and that first
  // measurement settles the column without motion either way.
  const [phase, setPhase] = useState<SidePhase>(open ? 'open' : 'gone')
  const [anim, setAnim] = useState<'open' | 'close' | null>(null)
  const [prev, setPrev] = useState({ want, measured, open })
  if (prev.want !== want || prev.measured !== measured || prev.open !== open) {
    const settling = !prev.measured && measured
    // A dock (a sheet coming beside the chat: the dock control, the window
    // widening) is not an open: the content is on screen already, so the
    // column lands at its width on the first frame, as a concession does.
    // Growing it from 0 would leave the card empty under the fading scrim.
    const docking = prev.open && open
    setPrev({ want, measured, open })
    if (want && phase !== 'open') {
      const instant = settling || docking
      setPhase(instant ? 'open' : 'entering')
      setAnim(instant ? null : 'open')
    } else if (!want && (measured || !open) && phase !== 'gone' && phase !== 'closing') {
      setPhase(settling ? 'gone' : 'closing')
      setAnim(settling ? null : 'close')
    }
  }

  const cardRef = useRef<HTMLElement>(null)

  // Entering: the column is drawn at width 0 first and opened on the next
  // frame, so the width transition has somewhere to start from.
  useEffect(() => {
    if (phase !== 'entering') return
    const id = window.requestAnimationFrame(() => setPhase('open'))
    return () => window.cancelAnimationFrame(id)
  }, [phase])
  useEffect(() => {
    if (anim === null) return
    const id = window.setTimeout(
      () => {
        setAnim(null)
        if (anim === 'close') setPhase((p) => (p === 'closing' ? 'gone' : p))
      },
      anim === 'open' ? OPEN_MS + 20 : CLOSE_MS + 20,
    )
    return () => window.clearTimeout(id)
  }, [anim])

  // The arrival edge, once per deliberate open (not for a dock or a reflow).
  const [arrivedFor, setArrivedFor] = useState(focusNonce)
  const [arrive, setArrive] = useState(false)
  if (phase === 'entering' && focusNonce !== arrivedFor) {
    setArrivedFor(focusNonce)
    setArrive(true)
  }
  useEffect(() => {
    if (!arrive) return
    const id = window.setTimeout(() => setArrive(false), ARRIVE_MS)
    return () => window.clearTimeout(id)
  }, [arrive])

  useLayoutEffect(() => {
    if (want && cardRef.current) claimHost(host, cardRef.current)
  })

  if (phase === 'gone') return null
  const state = phase === 'open' ? 'open' : 'closed'
  return (
    <>
      <Separator width={width} state={state} />
      <aside
        className="wsp-col"
        data-state={state}
        data-anim={anim ?? undefined}
        style={{ '--wsp-w': `${width}px` } as CSSProperties}
        aria-label={t('workspace.region')}
      >
        <section
          ref={cardRef}
          className="wsp"
          data-presentation="side"
          data-arrive={arrive || undefined}
          aria-labelledby="wsp-title"
          tabIndex={-1}
        />
      </aside>
    </>
  )
}

/** Pixels a press may travel and still count as a click on the separator. */
const CLICK_SLOP = 3

/**
 * The edge between the chat and the panel: drag it, use the arrow keys
 * (16 px, 64 with Shift; Home and End for the limits), or click it to step
 * through 340, 440 and 760 (the single-pointer alternative to dragging).
 * The width is persisted when the gesture ends.
 */
function Separator({ width, state }: { width: number; state: 'open' | 'closed' }) {
  const setWidth = useWorkspacePanel((s) => s.setWidth)
  const commitWidth = useWorkspacePanel((s) => s.commitWidth)
  // The widest the edge can reach in this frame, not the panel's own limit.
  const reach = useWorkspacePanel((s) => (s.dockFrame === null ? null : widestPanel(s.dockFrame)))
  const [dragging, setDragging] = useState(false)
  const drag = useRef<{ x: number; width: number; moved: boolean; id: number } | null>(null)

  const end = useCallback(
    (e: ReactPointerEvent<HTMLDivElement>, cancelled: boolean) => {
      const d = drag.current
      if (!d) return
      drag.current = null
      setDragging(false)
      delete document.body.dataset.dragging
      try {
        e.currentTarget.releasePointerCapture?.(d.id)
      } catch {
        /* already released */
      }
      if (d.moved) commitWidth()
      else if (!cancelled)
        setWidth(steppedWidth(d.width, useWorkspacePanel.getState().dockFrame), true)
    },
    [commitWidth, setWidth],
  )

  return (
    <div
      className="wsp-sep app-no-drag"
      role="separator"
      aria-orientation="vertical"
      aria-controls={PANEL_ID}
      aria-valuemin={PANEL_MIN}
      aria-valuemax={Math.max(PANEL_MIN, reach ?? PANEL_MAX)}
      aria-valuenow={width}
      aria-label={t('workspace.resize')}
      title={t('workspace.resize')}
      tabIndex={0}
      data-state={state}
      data-dragging={dragging || undefined}
      onPointerDown={(e) => {
        if (e.button !== 0) return
        e.preventDefault()
        drag.current = { x: e.clientX, width, moved: false, id: e.pointerId }
        try {
          e.currentTarget.setPointerCapture?.(e.pointerId)
        } catch {
          /* no capture in this environment */
        }
      }}
      onPointerMove={(e) => {
        const d = drag.current
        if (!d) return
        // The panel is on the right: dragging left widens it.
        const delta = d.x - e.clientX
        if (!d.moved) {
          if (Math.abs(delta) < CLICK_SLOP) return
          d.moved = true
          setDragging(true)
          document.body.dataset.dragging = 'true'
        }
        setWidth(resizedWidth(d.width, delta, useWorkspacePanel.getState().dockFrame))
      }}
      onPointerUp={(e) => end(e, false)}
      onPointerCancel={(e) => end(e, true)}
      onKeyDown={(e) => {
        const frame = useWorkspacePanel.getState().dockFrame
        const step = e.shiftKey ? PANEL_STEP_LARGE : PANEL_STEP
        let next: number | null = null
        if (e.key === 'ArrowLeft') next = resizedWidth(width, step, frame)
        else if (e.key === 'ArrowRight') next = resizedWidth(width, -step, frame)
        else if (e.key === 'Home') next = resizedWidth(PANEL_MIN, 0, frame)
        else if (e.key === 'End') next = resizedWidth(PANEL_MAX, 0, frame)
        if (next === null) return
        e.preventDefault()
        setWidth(next, true)
      }}
    >
      <span className="wsp-sep__grip" aria-hidden="true" />
    </div>
  )
}

/* ── Entry points ─────────────────────────────────────────────────────────── */

/** The strip's toggle, last among the session actions (design-ui.md 7.2). */
export function WorkspacePanelToggle() {
  const open = useWorkspacePanel((s) => s.open)
  const toggle = useWorkspacePanel((s) => s.toggle)
  const label = open ? t('workspace.toggle.hide') : t('workspace.toggle.show')
  return (
    <Button
      variant="ghost"
      size="icon"
      className="chat-desktop-actions__panel"
      aria-label={label}
      title={`${label} (${formatCombo(PANEL_COMBO)})`}
      aria-pressed={open}
      aria-controls={PANEL_ID}
      onClick={(e) => toggle(e.currentTarget)}
    >
      <PanelRight className="size-4 text-muted-foreground" strokeWidth={1.75} aria-hidden />
    </Button>
  )
}

/**
 * ⌘\ toggles the panel on its last tab; ⇧⌘B opens Browser, or closes the
 * panel when Browser is showing. (⇧⌘F, Files, stays with the shell's other
 * sheet shortcuts.) They work from inputs and over other sheets, as those do.
 */
export function useWorkspaceShortcuts(category: string) {
  useKeyboardShortcut(
    {
      combo: PANEL_COMBO,
      description: t('settings.shortcuts.workspacePanel'),
      category,
      allowInInputs: true,
      allowWithOverlays: true,
    },
    (e) => {
      e.preventDefault()
      useWorkspacePanel.getState().toggle()
    },
  )
  useKeyboardShortcut(
    {
      combo: BROWSER_COMBO,
      description: t('settings.shortcuts.browser'),
      category,
      allowInInputs: true,
      allowWithOverlays: true,
    },
    (e) => {
      e.preventDefault()
      useWorkspacePanel.getState().toggleTab('browser')
    },
  )
}
