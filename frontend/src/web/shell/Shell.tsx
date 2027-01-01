import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef } from 'react'
import { Outlet, useLocation, useNavigate } from 'react-router'
import { pendingGatewayUrlRequest } from '@/lib/credentials'
import { useSignPrompt } from '@/lib/sign-prompt'
import { t } from '@/i18n'
import '@/i18n/en/webShell'
import { listenForPushNavigation } from '@/services/web-push-navigation'
import { PaletteHost } from '@/web/features/palette/PaletteHost'
import '@/web/styles/shell.css'
import { useConnectGate } from './use-connect-gate'
import { useEdgeSwipe } from './edge-swipe'
import { PhoneBar } from './PhoneBar'
import { stepDrawn, useEscapeCloses, usePhonePage } from './phone-page'
import { Rail } from './Rail'
import { pathToSessionKey } from './session-url'
import { ShellToaster } from './ShellToaster'
import { useShell } from './shell-store'
import { usePaneWidth } from './use-pane-width'
import { useDocumentTitle } from './use-document-title'
import { useGatewayCacheSync } from './use-gateway-cache-sync'
import { PHONE_QUERY, useMediaQuery } from './use-media-query'
import { useRouteHandle } from './use-destination'
import { useScreenKeyboard } from './use-screen-keyboard'

// The list pane (sessions, filters, row menus) and the phone's pages load in
// their own chunk so the menu and the route paint without waiting for them.
const ListPane = lazy(async () => ({ default: (await import('./ListPane')).ListPane }))
const PhonePages = lazy(async () => ({ default: (await import('./PhonePages')).PhonePages }))

// Notices and the approval tray render nothing most of the time; they load
// just after first paint.
const ConnectionNotices = lazy(async () => ({
  default: (await import('./ConnectionNotices')).ConnectionNotices,
}))
const ApprovalTray = lazy(async () => ({ default: (await import('./ApprovalTray')).ApprovalTray }))

// The dialog that unlocks this browser; its form loads when it is asked for.
const UnlockDialogHost = lazy(async () => ({
  default: (await import('@/web/features/setup/UnlockDialogHost')).UnlockDialogHost,
}))

// Trade orders waiting for the owner, for the Inbox badge and the chats.
const TradeApprovalsSync = lazy(async () => ({
  default: (await import('@/web/features/trading/TradeApprovalsSync')).TradeApprovalsSync,
}))

// The first-run prompt carries the Settings copy; keep it out of the entry.
const SetupPrompt = lazy(async () => ({ default: (await import('./SetupPrompt')).SetupPrompt }))

// Rare screens: only fetched when a tab actually needs them.
const ConnectScreen = lazy(async () => ({
  default: (await import('./ConnectScreen')).ConnectScreen,
}))
const SignRequestSheet = lazy(async () => ({
  default: (await import('./SignRequestSheet')).SignRequestSheet,
}))
const DeviceScreen = lazy(async () => ({
  default: (await import('./DeviceScreen')).DeviceScreen,
}))
const GatewayUrlConfirmLazy = lazy(async () => ({
  default: (await import('./GatewayUrlConfirm')).GatewayUrlConfirm,
}))

function GatewayUrlConfirm() {
  if (!pendingGatewayUrlRequest()) return null
  return (
    <Suspense fallback={null}>
      <GatewayUrlConfirmLazy />
    </Suspense>
  )
}

function ListPaneFallback() {
  const { width } = usePaneWidth()
  return <div aria-hidden style={{ width }} className="list-pane" />
}

/**
 * The application shell (D6): `rail | list pane | main` from 768 px; below that
 * the page with a bar under it, whose pages open above the bar. Until the gateway accepts
 * this tab's credentials, the Connect screen stands in for all of it.
 */
export function Shell() {
  useGatewayCacheSync()
  const gate = useConnectGate()
  if (gate) {
    return (
      <>
        <Suspense fallback={null}>
          {gate === 'device_required' ? <DeviceScreen /> : <ConnectScreen reason={gate} />}
        </Suspense>
        <GatewayUrlConfirm />
        <ShellToaster />
      </>
    )
  }
  return (
    <>
      <Workspace />
      <SignRequestHost />
    </>
  )
}

/** The passkey confirmation sheet, loaded when a request first waits for one. */
function SignRequestHost() {
  const waiting = useSignPrompt((s) => s.prompt !== null)
  // What had the focus, the latest last. Kept from before the sheet opens: the button that
  // started the write is often disabled by then, and has lost it. A few of them, as the
  // latest may be in a dialog that asked first and is gone when the sheet closes.
  const focused = useRef<HTMLElement[]>([])
  useEffect(() => {
    const note = ({ target }: { target: EventTarget | null }) => {
      if (!(target instanceof HTMLElement) || target.closest('[data-sign-sheet]')) return
      focused.current = [...focused.current.filter((el) => el !== target), target].slice(-8)
    }
    // Safari gives a button that is clicked no focus, and takes it from what had it.
    const press = ({ target, detail }: MouseEvent) => {
      const button = detail > 0 && target instanceof Element && target.closest('button')
      if (button && document.activeElement?.contains(button)) note({ target: button })
    }
    document.addEventListener('focusin', note)
    document.addEventListener('click', press, true)
    return () => {
      document.removeEventListener('focusin', note)
      document.removeEventListener('click', press, true)
    }
  }, [])
  if (!waiting) return null
  return (
    <Suspense fallback={null}>
      <SignRequestSheet focused={focused} />
    </Suspense>
  )
}

function Workspace() {
  const phone = useMediaQuery(PHONE_QUERY)
  const paneOpen = useShell((s) => s.paneOpen)
  const navigate = useNavigate()
  const location = useLocation()
  const handle = useRouteHandle()
  const { page, open, close } = usePhonePage()
  const phonePage = phone ? page : null
  const typing = useScreenKeyboard(phone)
  useDocumentTitle()

  // A clicked approval notification (public/sw.js) routes this console to it.
  useEffect(() => listenForPushNavigation((path) => navigate(path)), [navigate])

  // Before any effect of the page being left runs: its cleanup can ask
  // which session the user is now on (`discardEmptySession`).
  useLayoutEffect(() => {
    stepDrawn()
    const { pathname } = location
    useShell.setState({
      openSession: pathname.startsWith('/chat/') ? pathToSessionKey(pathname) : null,
    })
  }, [location])

  // Settings has its own section list: the list pane steps aside while it is
  // open (the rail still reopens it) and comes back on the way out.
  const inSettings = location.pathname.startsWith('/settings')
  useEffect(() => {
    if (!inSettings || !useShell.getState().paneOpen) return
    useShell.setState({ paneOpen: false })
    return () => useShell.setState({ paneOpen: true })
  }, [inSettings])

  // Here and not on the page itself: its chunk may still be on the way after a
  // reload, when the chat already listens for the Escape that stops its turn.
  useEscapeCloses(
    phonePage !== null,
    useCallback(() => close(), [close]),
  )

  const openSessions = useCallback(() => open('sessions'), [open])
  useEdgeSwipe(phone, openSessions)

  return (
    // `.app-shell` (shell.css): the part of the window that can be seen; only its panes scroll.
    <div
      className="app-shell"
      data-foot={phone ? (typing ? 'keyboard' : 'bar') : undefined}
      data-covered={phonePage !== null || undefined}
    >
      {phone ? null : (
        <>
          <Rail />
          {paneOpen ? (
            <Suspense fallback={<ListPaneFallback />}>
              <ListPane />
            </Suspense>
          ) : null}
        </>
      )}
      <div className="flex min-w-0 flex-1 flex-col">
        <Suspense fallback={null}>
          <ConnectionNotices />
        </Suspense>
        <Suspense fallback={null}>
          <SetupPrompt />
        </Suspense>
        <div className="relative flex min-h-0 flex-1 flex-col">
          <main
            id="main-content"
            tabIndex={-1}
            inert={phonePage !== null}
            className="min-h-0 flex-1 overflow-auto outline-none"
          >
            {phone && handle?.unnamed ? <p className="phone-title">{t(handle.titleKey)}</p> : null}
            <Outlet />
          </main>
          {phone ? (
            <Suspense fallback={null}>
              <PhonePages />
            </Suspense>
          ) : null}
        </div>
        {phone ? <PhoneBar hidden={typing} /> : null}
      </div>
      <Suspense fallback={null}>
        <ApprovalTray />
      </Suspense>
      <Suspense fallback={null}>
        <TradeApprovalsSync />
      </Suspense>
      <Suspense fallback={null}>
        <UnlockDialogHost />
      </Suspense>
      {/* Toasts stack above the docked bar and the tray (shell.css). */}
      <ShellToaster />
      <PaletteHost />
      <GatewayUrlConfirm />
    </div>
  )
}
