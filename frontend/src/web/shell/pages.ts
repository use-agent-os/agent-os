import {
  Bell,
  CalendarClock,
  CandlestickChart,
  ChartColumn,
  GitPullRequest,
  History,
  House,
  ListChecks,
  MessagesSquare,
} from 'lucide-react'
import type { MessageKey } from '@/i18n'
import type { Destination } from '@/web/app/routes'

/**
 * Every page, in the order of the menu: the rail, the phone's bar and More, and
 * the command palette. Keys, never resolved copy.
 */
export interface PageEntry {
  id: Destination
  path: string
  titleKey: MessageKey
  descriptionKey: MessageKey
  icon: typeof House
}

export const PAGES: readonly PageEntry[] = [
  {
    id: 'sessions',
    path: '/sessions',
    titleKey: 'webShell.pageSessions',
    descriptionKey: 'webShell.pageSessionsDescription',
    icon: MessagesSquare,
  },
  {
    id: 'home',
    path: '/home',
    titleKey: 'webShell.pageHome',
    descriptionKey: 'webShell.pageHomeDescription',
    icon: House,
  },
  {
    id: 'inbox',
    path: '/inbox',
    titleKey: 'webShell.pageInbox',
    descriptionKey: 'webShell.pageInboxDescription',
    icon: Bell,
  },
  {
    id: 'tasks',
    path: '/tasks',
    titleKey: 'webShell.pageTasks',
    descriptionKey: 'webShell.pageTasksDescription',
    icon: ListChecks,
  },
  {
    id: 'github',
    path: '/github',
    titleKey: 'webShell.pageGithub',
    descriptionKey: 'webShell.pageGithubDescription',
    icon: GitPullRequest,
  },
  {
    id: 'automations',
    path: '/automations',
    titleKey: 'webShell.pageAutomations',
    descriptionKey: 'webShell.pageAutomationsDescription',
    icon: CalendarClock,
  },
  {
    id: 'usage',
    path: '/usage',
    titleKey: 'webShell.pageUsage',
    descriptionKey: 'webShell.pageUsageDescription',
    icon: ChartColumn,
  },
  {
    id: 'trading',
    path: '/trading',
    titleKey: 'webShell.pageTrading',
    descriptionKey: 'webShell.pageTradingDescription',
    icon: CandlestickChart,
  },
  {
    id: 'timeline',
    path: '/timeline',
    titleKey: 'webShell.pageTimeline',
    descriptionKey: 'webShell.pageTimelineDescription',
    icon: History,
  },
]

/** The pages with an item of their own; Sessions opens the list, whose head links to its page. */
export const MENU_PAGES = PAGES.filter((page) => page.id !== 'sessions')

/** The routes Sessions stands for: a chat, a new one, and the page of all of them. */
export function atSessions(pathname: string): boolean {
  return /^\/(chat|new|sessions)(\/|$)/.test(pathname)
}

export function atPath(pathname: string, path: string): boolean {
  return pathname === path || pathname.startsWith(`${path}/`)
}
