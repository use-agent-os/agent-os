import { useEffect, useRef } from 'react'
import { Outlet, useLocation, useNavigate } from 'react-router'
import { useKeyboardShortcut } from '@/components/KeyboardShortcuts'
import { PetOverlay } from '~/components/pet/PetOverlay'
import { Sidebar } from '~/components/Sidebar'
import { Toolbar } from '~/components/Toolbar'
import { UpdateNotices } from '~/components/UpdateNotices'
import { GITHUB_COMBO } from '~/components/sidebar/QuickActions'
import { sessionPath } from '~/components/sidebar/SessionRow'
import { t } from '~/i18n'
import { desktopApi } from '~/lib/desktop-api'
import { readLastSession } from '~/lib/last-session'
import { watchTyping } from '~/lib/typing'
import { useNotificationSignals } from '~/lib/use-notifications'
import { useTraySummary } from '~/lib/use-tray-summary'
import { useQuickAskRouting } from '~/lib/use-quick-ask'
import { bindGatewayEvents } from '~/stores/gateway'
import { useQuickAsk } from '~/stores/quick-ask'
import { useSettings } from '~/stores/settings'
import { useTradingUi } from '~/stores/trading-ui'
import { useUi } from '~/stores/ui'
import { bindUpdateEvents } from '~/stores/updates'
import { bindBootstrapEvents } from '~/stores/bootstrap'
import { SetupOverlay } from '~/views/setup/SetupOverlay'
import { JobsPanel } from '~/views/jobs/JobsPanel'
import { SettingsPanel } from '~/views/settings/SettingsPanel'
import { SkillsPanel } from '~/views/skills/SkillsPanel'
import { WalletSheetHost } from '~/views/trading/WalletSheet'
import { useDeskToggle } from '~/views/trading/desk/useDeskToggle'
import { useGitHubOffered, useGitHubSync } from '~/views/github/use-github-sync'
import {
  FILES_COMBO,
  useWorkspaceShortcuts,
  WorkspacePanelHost,
} from '~/views/workspace/WorkspacePanel'

/** Window chrome: translucent full-height sidebar, then toolbar + routed content. */
export function AppShell() {
  useEffect(() => bindGatewayEvents(), [])
  useEffect(() => bindUpdateEvents(), [])
  useEffect(() => bindBootstrapEvents(), [])
  useEffect(() => watchTyping(), [])
  useOpenSettingsFromMenu()
  useShellShortcuts()
  useLaunchView()
  useNotificationSignals()
  useTraySummary()
  useQuickAskRouting()
  useGitHubSync()
  const github = useGitHubOffered()
  // The wallet sheet stands while the chat behind it is drawn anew, and the chat takes the
  // focus then: the password typed into the sheet went into a message. Nothing behind it
  // can have the focus. What lies above the sheet is not in here.
  const behindWallets = useTradingUi((s) => s.walletSheet !== null)

  return (
    <div className="flex h-full">
      <div className="contents" inert={behindWallets}>
        <Sidebar />
        <div className="mac-content flex min-w-0 flex-1 flex-col">
          {/* Sibling of the toolbar so the view's backdrop starts at the top of
            the column rather than under the chrome. See .mac-canvas. */}
          <div className="mac-canvas" aria-hidden />
          <Toolbar />
          <main className="relative z-[2] min-h-0 flex-1 overflow-auto" data-selectable>
            <Outlet />
          </main>
        </div>
      </div>
      {/* Layers over the whole window, whichever route is showing. */}
      <JobsPanel />
      <SkillsPanel />
      <SettingsPanel />
      <WalletSheetHost />
      {/* The workspace panel's content, and its sheet. Beside a chat it is
          drawn in the session route's column instead (WorkspaceSide). */}
      <WorkspacePanelHost />
      {github ? <GitHubShortcut /> : null}
      <PetOverlay />
      {/* First run: installs the engine before anything else is usable. */}
      <SetupOverlay />
      {/* One toast per release step: Update, Restart, Restart gateway. */}
      <UpdateNotices />
    </div>
  )
}

/** The app menu's "Settings…" item (⌘, at the OS level) arrives over IPC. */
function useOpenSettingsFromMenu() {
  const openSettings = useUi((s) => s.openSettings)
  useEffect(() => desktopApi().settings.onOpenRequested(() => openSettings()), [openSettings])
}

/** Mirrors the Claude desktop app wherever the two share an action:
 *  ⌘, settings · ⌘N new session · ⌘B sidebar · ⇧⌘K search · ⌘/ shortcuts ·
 *  ⇧⌘F files · ⇧⌘B browser · ⌘\ workspace panel · ⌘[ ⌘] back / forward ·
 *  ⇧⌘[ ⇧⌘] previous / next session. AgentOS's own sheets keep their keys:
 *  ⇧⌘S skills · ⇧⌘J jobs · ⇧⌘T trading desk · ⇧⌘G GitHub work, while the
 *  gateway has it (GitHubShortcut). Registered with the console's
 *  registry so they show in its cheat sheet and respect open overlays. */
export function useShellShortcuts() {
  const navigate = useNavigate()
  const toggleSettings = useUi((s) => s.toggleSettings)
  const toggleSidebar = useUi((s) => s.toggleSidebar)
  const toggleSkills = useUi((s) => s.toggleSkills)
  const toggleJobs = useUi((s) => s.toggleJobs)
  const toggleFiles = useUi((s) => s.toggleFiles)
  const openSettings = useUi((s) => s.openSettings)
  const requestSearchFocus = useUi((s) => s.requestSearchFocus)
  const desk = useDeskToggle()
  const category = t('settings.shortcuts.app')

  // Sheets toggle even while one is up: ⇧⌘S over Settings swaps to Skills,
  // and pressed again it closes, the way ⌘, already behaves.
  useKeyboardShortcut(
    {
      combo: 'mod+shift+s',
      description: t('settings.shortcuts.skills'),
      category,
      allowInInputs: true,
      allowWithOverlays: true,
    },
    (e) => {
      e.preventDefault()
      toggleSkills()
    },
  )
  useKeyboardShortcut(
    {
      combo: 'mod+shift+j',
      description: t('settings.shortcuts.jobs'),
      category,
      allowInInputs: true,
      allowWithOverlays: true,
    },
    (e) => {
      e.preventDefault()
      toggleJobs()
    },
  )
  useKeyboardShortcut(
    {
      combo: FILES_COMBO,
      description: t('settings.shortcuts.files'),
      category,
      allowInInputs: true,
      allowWithOverlays: true,
    },
    (e) => {
      e.preventDefault()
      // The workspace panel on Files; pressed while Files is showing, it closes.
      toggleFiles()
    },
  )
  useWorkspaceShortcuts(category)

  useKeyboardShortcut(
    {
      combo: 'mod+shift+t',
      description: t('settings.shortcuts.trading'),
      category,
      allowInInputs: true,
    },
    (e) => {
      e.preventDefault()
      desk.toggle()
    },
  )

  useKeyboardShortcut(
    {
      combo: 'mod+,',
      description: t('settings.shortcuts.settings'),
      category,
      allowInInputs: true,
      allowWithOverlays: true,
    },
    (e) => {
      e.preventDefault()
      toggleSettings()
    },
  )
  useKeyboardShortcut(
    {
      combo: 'mod+n',
      description: t('settings.shortcuts.newSession'),
      category,
      allowInInputs: true,
    },
    (e) => {
      e.preventDefault()
      // At the desk a new session is a fresh desk session, as ⌘⇧O, `/new` and
      // the pen button make it: the keyless home is Chat mode, so going there
      // would leave the desk.
      const startFreshDesk = useTradingUi.getState().startFreshDesk
      if (startFreshDesk) {
        startFreshDesk()
        return
      }
      void navigate('/sessions')
      // The chat usually stays mounted across the new session, so it will not
      // take focus by itself: ask for it, or typing goes nowhere (#3524). The
      // desk asks once its fresh session is minted.
      useUi.getState().requestComposerFocus()
    },
  )
  useKeyboardShortcut(
    {
      combo: 'mod+b',
      description: t('settings.shortcuts.toggleSidebar'),
      category,
      allowInInputs: true,
    },
    (e) => {
      e.preventDefault()
      toggleSidebar()
    },
  )
  useKeyboardShortcut(
    {
      combo: 'mod+shift+k',
      description: t('settings.shortcuts.search'),
      category,
      allowInInputs: true,
    },
    (e) => {
      e.preventDefault()
      requestSearchFocus()
    },
  )
  useKeyboardShortcut(
    {
      combo: 'mod+/',
      description: t('settings.shortcuts.shortcutsList'),
      category,
      allowInInputs: true,
      allowWithOverlays: true,
    },
    (e) => {
      e.preventDefault()
      openSettings('shortcuts')
    },
  )
  // ⌘[ / ⌘] walk the router's history. Matched on the physical key: with
  // Shift held, e.key reads '{' / '}', so the code is the stable name.
  useKeyboardShortcut(
    { combo: 'mod+bracketleft', description: t('settings.shortcuts.back'), category },
    (e) => {
      e.preventDefault()
      void navigate(-1)
    },
  )
  useKeyboardShortcut(
    { combo: 'mod+bracketright', description: t('settings.shortcuts.forward'), category },
    (e) => {
      e.preventDefault()
      void navigate(1)
    },
  )
  useKeyboardShortcut(
    {
      combo: 'mod+shift+bracketleft',
      description: t('settings.shortcuts.previousSession'),
      category,
      allowInInputs: true,
    },
    (e) => {
      e.preventDefault()
      const to = adjacentSessionHref(-1)
      if (to) void navigate(to)
    },
  )
  useKeyboardShortcut(
    {
      combo: 'mod+shift+bracketright',
      description: t('settings.shortcuts.nextSession'),
      category,
      allowInInputs: true,
    },
    (e) => {
      e.preventDefault()
      const to = adjacentSessionHref(1)
      if (to) void navigate(to)
    },
  )
}

/**
 * ⇧⌘G opens GitHub work. A component, so that the key is bound and listed only
 * while the gateway has it. On the page already, the opened ticket stays open.
 */
export function GitHubShortcut() {
  const navigate = useNavigate()
  const { pathname } = useLocation()
  useKeyboardShortcut(
    {
      combo: GITHUB_COMBO,
      description: t('settings.shortcuts.github'),
      category: t('settings.shortcuts.app'),
      allowInInputs: true,
    },
    (e) => {
      e.preventDefault()
      if (pathname !== '/github') void navigate('/github')
    },
  )
  return null
}

/**
 * The route of the session row above (-1) or below (1) the open one, in the
 * order the sidebar shows them; from no open session, the first or last row.
 * Reads the rendered rows so folded folders and the search filter count the
 * way the user sees them. Null when the sidebar lists nothing to move to.
 */
export function adjacentSessionHref(step: 1 | -1): string | null {
  const rows = Array.from(
    document.querySelectorAll<HTMLAnchorElement>('.mac-sidebar a.mac-session[href]'),
  )
  if (rows.length === 0) return null
  const current = rows.findIndex((row) => row.getAttribute('aria-current') === 'page')
  const index = current === -1 ? (step === 1 ? 0 : rows.length - 1) : current + step
  const target = rows[index]
  if (!target || index === current) return null
  // Hash router: the href is '#/sessions/…'.
  return target.getAttribute('href')?.replace(/^#/, '') ?? null
}

/**
 * "Open at launch: Last session". Runs once, after settings have loaded and
 * only while still on the keyless home route, so a deep link or a click that
 * beat the settings read is never overridden.
 */
export function useLaunchView() {
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const loaded = useSettings((s) => s.loaded)
  const launchView = useSettings((s) => s.settings.general.launchView)
  const done = useRef(false)
  useEffect(() => {
    if (done.current || !loaded) return
    done.current = true
    if (launchView !== 'last') return
    // A window opened for a Quick Ask already has somewhere to be.
    if (useQuickAsk.getState().queue.length > 0) return
    const last = readLastSession()
    if (last && (pathname === '/sessions' || pathname === '/')) {
      void navigate(sessionPath(last), { replace: true })
    }
  }, [loaded, launchView, pathname, navigate])
}
