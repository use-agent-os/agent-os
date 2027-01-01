import { lazy, Suspense, type ReactNode } from 'react'
import { Navigate, useLocation, type RouteObject } from 'react-router'
import type { MessageKey } from '@/i18n'
import '@/i18n/en/webShell'
import { useEntrance } from '@/web/motion/motion-state'
import { LEGACY_PAGE_PATHS, LEGACY_SETTINGS_PATHS, legacyRedirect } from './legacy-redirect'
import { useCreated, useRouteHandle } from '@/web/shell/use-destination'
import { NotFound, RoutePending } from './fallbacks'
import { RouteErrorBoundary } from './RouteErrorBoundary'

/** Per-route metadata the shell reads (document title, current destination). */
export interface RouteHandle {
  titleKey: MessageKey
  /** The page of the menu this route belongs to. */
  destination: Destination
  /** Its own first heading does not name the page: on a phone the shell does (Shell.tsx). */
  unnamed?: true
}

export type Destination =
  | 'chat'
  | 'new'
  | 'home'
  | 'sessions'
  | 'tasks'
  | 'usage'
  | 'trading'
  | 'automations'
  | 'github'
  | 'inbox'
  | 'timeline'
  | 'settings'

/** Redirect a legacy URL (by path and query) before rendering a current route. */
function LegacyAware({ children }: { children: ReactNode }) {
  const { pathname, search, hash } = useLocation()
  const target = legacyRedirect(pathname, search)
  if (target) return <Navigate replace to={`${target}${hash}`} />
  return <>{children}</>
}

function LegacyRedirect() {
  const { pathname, search, hash } = useLocation()
  const target = legacyRedirect(pathname, search) ?? '/chat'
  return <Navigate replace to={`${target}${hash}`} />
}

// Destinations load in their own chunks.
const ChatPage = lazy(async () => ({
  default: (await import('@/web/features/chat/ChatPage')).ChatPage,
}))
const SettingsPage = lazy(async () => ({
  default: (await import('@/web/features/settings/SettingsPage')).SettingsPage,
}))
const NewSessionPage = lazy(async () => ({
  default: (await import('@/web/features/chat/NewSessionPage')).NewSessionPage,
}))
const HomePage = lazy(async () => ({
  default: (await import('@/web/features/home/HomePage')).HomePage,
}))
const TaskManagerPage = lazy(async () => ({
  default: (await import('@/web/features/tasks/TaskManagerPage')).TaskManagerPage,
}))
const UsagePage = lazy(async () => ({
  default: (await import('@/web/features/usage/UsagePage')).UsagePage,
}))
const TradingPage = lazy(async () => ({
  default: (await import('@/web/features/trading/TradingPage')).TradingPage,
}))
const InboxPage = lazy(async () => ({
  default: (await import('@/web/features/inbox/InboxPage')).InboxPage,
}))
// A thin route module: the initial bundle then lists one chunk to preload for
// this route, not every chunk the page shares (the entry is at its budget).
const TimelineRoute = lazy(() => import('@/web/features/timeline/route'))
const GitHubRoute = lazy(() => import('@/web/features/github/route'))
const SessionsPage = lazy(async () => ({
  default: (await import('@/web/features/sessions/SessionsPage')).SessionsPage,
}))
const AutomationsPage = lazy(async () => ({
  default: (await import('@/web/features/automations/AutomationsPage')).AutomationsPage,
}))
const McpOAuthCallback = lazy(async () => ({
  default: (await import('@/web/features/settings/McpOAuthCallback')).McpOAuthCallback,
}))
const ChatIndex = lazy(async () => ({
  default: (await import('@/web/features/chat/ChatPage')).ChatIndex,
}))

/** Beside the page inside its Suspense: there when the page is, not while it loads. */
function PageEntrance() {
  useEntrance('page', 'main-content', !useCreated())
  return null
}

function Lazy({ children }: { children: ReactNode }) {
  const page = useRouteHandle()?.destination
  return (
    <Suspense fallback={<RoutePending />}>
      {children}
      {/* React keeps what stands at the same place in two routes: another page, another one. */}
      <PageEntrance key={page} />
    </Suspense>
  )
}

function destination(
  path: string,
  dest: Destination,
  titleKey: MessageKey,
  element: ReactNode,
  extra?: Pick<RouteHandle, 'unnamed'>,
): RouteObject {
  const handle: RouteHandle = { titleKey, destination: dest, ...extra }
  return { path, element: <LegacyAware>{element}</LegacyAware>, handle }
}

/** The current routes, relative to the console base path (D5). */
export const DESTINATION_ROUTES: RouteObject[] = [
  destination(
    'chat',
    'chat',
    'webShell.pageChat',
    <Lazy>
      <ChatIndex />
    </Lazy>,
  ),
  destination(
    'chat/:agent/*',
    'chat',
    'webShell.pageChat',
    <Lazy>
      <ChatPage />
    </Lazy>,
  ),
  destination(
    'new',
    'new',
    'webShell.pageNew',
    <Lazy>
      <NewSessionPage />
    </Lazy>,
    { unnamed: true },
  ),
  destination(
    'home',
    'home',
    'webShell.pageHome',
    <Lazy>
      <HomePage />
    </Lazy>,
    { unnamed: true },
  ),
  destination(
    'sessions',
    'sessions',
    'webShell.pageSessions',
    <Lazy>
      <SessionsPage />
    </Lazy>,
  ),
  destination(
    'tasks',
    'tasks',
    'webShell.pageTasks',
    <Lazy>
      <TaskManagerPage />
    </Lazy>,
  ),
  destination(
    'usage',
    'usage',
    'webShell.pageUsage',
    <Lazy>
      <UsagePage />
    </Lazy>,
  ),
  destination(
    'trading',
    'trading',
    'webShell.pageTrading',
    <Lazy>
      <TradingPage />
    </Lazy>,
  ),
  destination(
    'automations',
    'automations',
    'webShell.pageAutomations',
    <Lazy>
      <AutomationsPage />
    </Lazy>,
  ),
  destination(
    'github',
    'github',
    'webShell.pageGithub',
    <Lazy>
      <GitHubRoute />
    </Lazy>,
  ),
  destination(
    'inbox',
    'inbox',
    'webShell.pageInbox',
    <Lazy>
      <InboxPage />
    </Lazy>,
  ),
  destination(
    'timeline',
    'timeline',
    'webShell.pageTimeline',
    <Lazy>
      <TimelineRoute />
    </Lazy>,
  ),
  destination(
    'settings',
    'settings',
    'webShell.pageSettings',
    <Lazy>
      <SettingsPage />
    </Lazy>,
    { unnamed: true },
  ),
  destination(
    'settings/:section',
    'settings',
    'webShell.pageSettings',
    <Lazy>
      <SettingsPage />
    </Lazy>,
  ),
]

/** Every legacy top-level path that only redirects. */
export const LEGACY_PATHS: string[] = [
  ...Object.keys(LEGACY_PAGE_PATHS),
  ...Object.keys(LEGACY_SETTINGS_PATHS),
]

export const webRouteChildren: RouteObject[] = [
  { index: true, element: <Navigate replace to="chat" /> },
  ...DESTINATION_ROUTES.map((route) => ({ ...route, errorElement: <RouteErrorBoundary /> })),
  // MCP OAuth finishes at this exact path, query intact, before any redirect.
  {
    path: 'mcp/oauth/callback',
    element: (
      <Lazy>
        <McpOAuthCallback />
      </Lazy>
    ),
    handle: { titleKey: 'webShell.pageSettings', destination: 'settings' } satisfies RouteHandle,
  },
  ...LEGACY_PATHS.map((path) => ({ path, element: <LegacyRedirect /> })),
  {
    path: '*',
    element: <NotFound />,
    handle: { titleKey: 'webShell.pageNotFound', destination: 'home' } satisfies RouteHandle,
  },
]
