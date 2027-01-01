import { useCallback, useEffect, useRef } from 'react'
import { useLocation, useNavigate, useNavigationType } from 'react-router'
import { useShell } from './shell-store'

/** The pages the phone's bar opens above itself: the list of sessions, or More. */
export type PhonePage = 'sessions' | 'more'

const BAR_ITEM = 'data-phone-page'
/** On the bar's button that opens the page, so closing it can give the focus back. */
export const phonePageButton = (page: PhonePage) => ({ [BAR_ITEM]: page })

function pageOf(state: unknown): PhonePage | null {
  const page = (state as { phonePage?: unknown } | null)?.phonePage
  return page === 'sessions' || page === 'more' ? page : null
}

export function focusMain(): void {
  document.getElementById('main-content')?.focus({ preventScroll: true })
}

/**
 * The entry a step was last taken from. A second tap or a held key can arrive
 * before the first step has been drawn, and sees the page as it was before.
 */
let step: { from: string; at: number } | null = null

/** Whether nothing is under way from this entry; the limit is for a step that led nowhere. */
function mayStep(from: string): boolean {
  const at = performance.now()
  if (step?.from === from && at - step.at < 1000) return false
  step = { from, at }
  return true
}

/** The shell has drawn an entry of the history (Shell.tsx): the next step may be taken. */
export function stepDrawn(): void {
  step = null
}

/** What to do once the page has closed and the bar has the focus again. */
let afterClose: (() => void) | null = null

/**
 * The phone page is an entry of the browser's history on top of the route it
 * was opened from: Back closes it, and what is chosen on it takes its place.
 */
export function usePhonePage() {
  const location = useLocation()
  const navigate = useNavigate()
  const page = pageOf(location.state)

  const open = useCallback(
    (next: PhonePage) => {
      if (next === page || !mayStep(location.key)) return
      const { pathname, search, hash, state } = location
      navigate(
        { pathname, search, hash },
        { state: { ...(state as object | null), phonePage: next }, replace: page !== null },
      )
    },
    [location, navigate, page],
  )

  const close = useCallback(
    (then: (() => void) | null = null) => {
      if (!mayStep(location.key)) return
      afterClose = then
      navigate(-1)
    },
    [location.key, navigate],
  )

  const toggle = useCallback(
    (next: PhonePage) => (next === page ? close() : open(next)),
    [close, open, page],
  )

  /** For a link on or beside the page: choosing the route it covers only closes it. */
  const onChoose = useCallback(
    (event: { preventDefault(): void }, to: string) => {
      if (page === null || to !== location.pathname + location.search) return
      event.preventDefault()
      close(focusMain)
    },
    [close, location, page],
  )

  return { page, open, close, toggle, onChoose }
}

/** `navigate` for the menus: from a phone page it takes the page's place in the history. */
export function useMenuNavigate(): (to: string) => void {
  const navigate = useNavigate()
  const { page, close } = usePhonePage()
  const location = useLocation()
  return useCallback(
    (to) => {
      if (page !== null && to === location.pathname + location.search) close(focusMain)
      else navigate(to, { replace: page !== null })
    },
    [navigate, page, close, location],
  )
}

/** New session, with the agent the Sessions list is filtered to. */
export function useNewSession(): () => void {
  const navigate = useMenuNavigate()
  const agent = useShell((s) => s.filters.agent)
  return () => navigate(agent ? `/new?agent=${encodeURIComponent(agent)}` : '/new')
}

/** Moves the focus into the page as it opens, and to where it belongs as it closes. */
export function usePhonePageFocus(page: PhonePage | null, content: () => HTMLElement | null) {
  const how = useNavigationType()
  const was = useRef<PhonePage | null>(null)
  useEffect(() => {
    const before = was.current
    was.current = page
    if (page === before) return
    if (page) {
      content()?.focus({ preventScroll: true })
      return
    }
    const then = afterClose
    afterClose = null
    // Closed by hand (Escape, Back, the same item): back to the bar. Something
    // was chosen: into the page it opened.
    if (how === 'POP') document.querySelector<HTMLElement>(`[${BAR_ITEM}='${before}']`)?.focus()
    else focusMain()
    then?.()
  }, [page, how, content])
}

/** Keeps what is left of a held Escape from anything else, until the key is up. */
function swallowHeldEscape(): void {
  const stop = () => {
    window.removeEventListener('keydown', onKeyDown, true)
    window.removeEventListener('keyup', stop, true)
  }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key !== 'Escape' || !e.repeat) return stop()
    e.preventDefault()
    e.stopImmediatePropagation()
  }
  window.addEventListener('keydown', onKeyDown, true)
  window.addEventListener('keyup', stop, true)
}

/**
 * Escape closes the open page, and nothing under it hears that Escape: the chat
 * stops its running turn on one. Heard on <body>, so whatever loads first the
 * order is the same: menus and dialogs above the page (they listen while the
 * event comes down) and its own fields go first, the console's shortcuts (on the
 * document) last.
 */
export function useEscapeCloses(open: boolean, close: () => void): void {
  useEffect(() => {
    if (!open) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.isComposing || e.keyCode === 229) return
      e.stopPropagation()
      // Taken by a menu or a dialog, or the rest of the press that closed one.
      if (e.defaultPrevented || e.repeat) return
      e.preventDefault()
      swallowHeldEscape()
      close()
    }
    document.body.addEventListener('keydown', onKeyDown)
    return () => document.body.removeEventListener('keydown', onKeyDown)
  }, [open, close])
}
