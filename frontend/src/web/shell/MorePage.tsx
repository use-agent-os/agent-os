import { Search, Settings } from 'lucide-react'
import type { KeyboardEvent, ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useLocation } from 'react-router'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webShell'
import { AgentSwitcher } from './AgentSwitcher'
import { atPath, PAGES } from './pages'
import { usePhonePage } from './phone-page'
import { fetchSessions, SESSIONS_QUERY_KEY, SESSIONS_REFRESH_MS } from './session-data'
import { sessionIsRunning } from './session-list'
import { useShell } from './shell-store'
import { StatusMenu } from './StatusMenu'

/** Home and Inbox have their own item in the bar; Sessions there opens the list, not the page. */
const MORE_PAGES = PAGES.filter((page) => page.id !== 'home' && page.id !== 'inbox')

/** Arrow keys, Home and End move between the rows (Tab still works). */
function onListKeyDown(e: KeyboardEvent<HTMLElement>) {
  // On a row with a menu, ArrowDown opens it.
  if (e.defaultPrevented || !['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return
  const rows = [...e.currentTarget.querySelectorAll<HTMLElement>('.more-row')]
  // Not from inside an open menu, whose keys arrive here through its portal.
  const at = rows.indexOf(document.activeElement as HTMLElement)
  if (at < 0) return
  const next =
    e.key === 'Home'
      ? 0
      : e.key === 'End'
        ? rows.length - 1
        : (at + (e.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length
  e.preventDefault()
  rows[next]?.focus()
}

/**
 * How many sessions there are and whether one runs, from the list's cache (read,
 * not polled: the list itself owns the poll).
 */
function SessionsCount() {
  const rpc = useRpc()
  const { data } = useQuery({
    queryKey: SESSIONS_QUERY_KEY,
    queryFn: () => fetchSessions(rpc),
    staleTime: SESSIONS_REFRESH_MS,
  })
  const rows = data?.rows ?? []
  if (rows.length === 0) return null
  const running = rows.filter(sessionIsRunning).length
  return (
    <span className="page-count">
      {running > 0 ? (
        <>
          <span aria-hidden data-live className="status-dot motion-status size-1.5 text-accent" />
          <span className="sr-only">{t('webShell.pagesCountRunning', { count: running })}, </span>
        </>
      ) : null}
      {rows.length}
    </span>
  )
}

function MoreLink({
  to,
  icon,
  label,
  description,
  count,
}: {
  to: string
  icon: ReactNode
  label: string
  description?: string
  count?: ReactNode
}) {
  const { pathname } = useLocation()
  const { onChoose } = usePhonePage()
  return (
    <li>
      <Link
        to={to}
        replace
        viewTransition
        onClick={(event) => onChoose(event, to)}
        aria-current={atPath(pathname, to) ? 'page' : undefined}
        aria-description={description}
        className="more-row press"
      >
        {icon}
        <span className="min-w-0 flex-1 truncate">{label}</span>
        {count}
      </Link>
    </li>
  )
}

/** The phone's More: the agent, search, every page the bar does not hold, Settings and status. */
export function MorePage() {
  const { close } = usePhonePage()
  const setPaletteOpen = useShell((s) => s.setPaletteOpen)
  return (
    <div onKeyDown={onListKeyDown} className="flex min-h-0 flex-1 flex-col">
      <h2 className="more-title px-5 pt-3 pb-2 text-section leading-7">
        <span aria-hidden className="shell-brand-mark" />
        {t('webShell.railMore')}
      </h2>
      <div className="more-list scroll-contained">
        <AgentSwitcher row />
        <button
          type="button"
          className="more-row press"
          // Closed first: the search then gives the focus back to the bar.
          onClick={() => close(() => setPaletteOpen(true))}
        >
          <Search aria-hidden />
          <span>{t('webShell.railSearch')}</span>
        </button>
        <hr />
        <ul role="list">
          {MORE_PAGES.map((page) => (
            <MoreLink
              key={page.id}
              to={page.path}
              icon={<page.icon aria-hidden />}
              label={t(page.titleKey)}
              description={t(page.descriptionKey)}
              count={page.id === 'sessions' ? <SessionsCount /> : null}
            />
          ))}
        </ul>
        <hr />
        <ul role="list">
          <MoreLink
            to="/settings"
            icon={<Settings aria-hidden />}
            label={t('webShell.pageSettings')}
          />
        </ul>
        <StatusMenu row />
      </div>
    </div>
  )
}
