import {
  CalendarClock,
  FolderOpen,
  GitPullRequest,
  Globe,
  PenSquare,
  Sparkles,
  Workflow,
  type LucideIcon,
} from 'lucide-react'
import { Link, NavLink } from 'react-router'
import { formatCombo } from '@/components/KeyboardShortcuts'
import { t, type MessageKey } from '~/i18n'
import { useUi } from '~/stores/ui'
import { useWorkspacePanel, type WorkspaceTab } from '~/stores/workspace-panel'
import { useGitHubOffered } from '~/views/github/use-github-sync'
import { PANEL_ID } from '~/views/workspace/host'
import { BROWSER_COMBO, FILES_COMBO } from '~/views/workspace/WorkspacePanel'

/** Opens the GitHub page (AppShell binds it). */
export const GITHUB_COMBO = 'mod+shift+g'

interface Action {
  label: MessageKey
  icon: LucideIcon
  shortcut?: readonly string[]
  /** Navigate here. */
  to?: string
  /** It is a page of its own, and the row shows when one is there. */
  page?: true
  /** Or open a panel over the window instead of navigating. */
  panel?: 'jobs' | 'skills'
  /** Or show a tab of the workspace panel that has a row and a shortcut of its own. */
  workspace?: Exclude<WorkspaceTab, 'session'>
  /** For the tooltip, where the row shows no keycaps. */
  combo?: string
  /** Only while the gateway has GitHub work: an older one has nothing to show there. */
  github?: true
}

/** Trading is not here on purpose: it is a mode of the chat (the pill at the top). */
export const QUICK_ACTIONS: readonly Action[] = [
  { to: '/sessions', label: 'sidebar.new', icon: PenSquare, shortcut: ['⌘', 'N'] },
  { panel: 'skills', label: 'sidebar.skills', icon: Sparkles },
  { panel: 'jobs', label: 'sidebar.jobs', icon: CalendarClock },
  { workspace: 'files', label: 'sidebar.files', icon: FolderOpen },
  { workspace: 'browser', label: 'sidebar.browser', icon: Globe },
  { to: '/flows', label: 'sidebar.flows', icon: Workflow, page: true },
  {
    to: '/github',
    label: 'sidebar.github',
    icon: GitPullRequest,
    combo: GITHUB_COMBO,
    page: true,
    github: true,
  },
]

/** Fixed destinations above the session list. */
export function QuickActions() {
  const jobsOpen = useUi((s) => s.jobsOpen)
  const skillsOpen = useUi((s) => s.skillsOpen)
  const openJobs = useUi((s) => s.openJobs)
  const openSkills = useUi((s) => s.openSkills)
  const toggleFiles = useUi((s) => s.toggleFiles)
  const requestComposerFocus = useUi((s) => s.requestComposerFocus)
  const panelOpen = useWorkspacePanel((s) => s.open)
  const panelTab = useWorkspacePanel((s) => s.tab)
  const toggleTab = useWorkspacePanel((s) => s.toggleTab)
  const github = useGitHubOffered()
  const panels = {
    jobs: { open: jobsOpen, show: openJobs },
    skills: { open: skillsOpen, show: openSkills },
  } as const
  // Files and Browser toggle their tab of the workspace panel, as ⇧⌘F and
  // ⇧⌘B do; each row reads as expanded while the panel shows its tab.
  const workspace = {
    files: { combo: FILES_COMBO, toggle: (el: HTMLElement) => toggleFiles(el) },
    browser: { combo: BROWSER_COMBO, toggle: (el: HTMLElement) => toggleTab('browser', el) },
  } as const

  return (
    <nav aria-label={t('shell.brand')} className="flex flex-col gap-px px-2">
      {QUICK_ACTIONS.map((action) => {
        if (action.github && !github) return null
        const { to, panel, workspace: tab, label, icon: Icon, shortcut, combo } = action
        // New session is no place one is at: every session's address begins with its own.
        const Row = action.page ? NavLink : Link
        const body = (
          <>
            <Icon
              className="size-4 shrink-0 text-muted-foreground"
              strokeWidth={1.75}
              aria-hidden
            />
            <span className="flex-1 truncate">{t(label)}</span>
            {shortcut ? (
              <span className="flex gap-0.5" aria-hidden>
                {shortcut.map((k) => (
                  <kbd key={k} className="kbd">
                    {k}
                  </kbd>
                ))}
              </span>
            ) : null}
          </>
        )
        if (tab) {
          return (
            <button
              key={label}
              type="button"
              className="mac-row w-full app-no-drag"
              aria-expanded={panelOpen && panelTab === tab}
              aria-controls={PANEL_ID}
              title={`${t(label)} (${formatCombo(workspace[tab].combo)})`}
              onClick={(e) => workspace[tab].toggle(e.currentTarget)}
            >
              {body}
            </button>
          )
        }
        if (panel) {
          return (
            <button
              key={label}
              type="button"
              className="mac-row w-full app-no-drag"
              aria-haspopup="dialog"
              aria-expanded={panels[panel].open}
              onClick={panels[panel].show}
            >
              {body}
            </button>
          )
        }
        return (
          <Row
            key={label}
            to={to ?? '/'}
            className="mac-row"
            title={combo ? `${t(label)} (${formatCombo(combo)})` : undefined}
            // New session, as ⌘N: the chat stays mounted, so it is asked for
            // the composer (on the home itself the route does not even change).
            onClick={to === '/sessions' ? requestComposerFocus : undefined}
          >
            {body}
          </Row>
        )
      })}
    </nav>
  )
}
