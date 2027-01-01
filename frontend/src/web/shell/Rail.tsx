import { MessagesSquare, Plus, Search, Settings } from 'lucide-react'
import { lazy, Suspense, useEffect, useRef } from 'react'
import { useLocation } from 'react-router'
import { t } from '@/i18n'
import '@/i18n/en/webShell'
import { Button } from '@/web/components/ui/button'
import { InboxLink } from './InboxLink'
import { atSessions, MENU_PAGES } from './pages'
import { RailLink, RailMark, RailTip } from './RailLink'
import { useNewSession } from './phone-page'
import { useShell } from './shell-store'

// The two menus load just after first paint, keeping Radix's menu machinery
// out of the entry chunk. Their placeholders have the same box and name.
const AgentSwitcher = lazy(async () => ({
  default: (await import('./AgentSwitcher')).AgentSwitcher,
}))
const StatusMenu = lazy(async () => ({ default: (await import('./StatusMenu')).StatusMenu }))

/** Where the pages fade out at the ends of their box (shell.css `.rail-pages`), in px. */
const EDGE_PX = 8

function MenuPlaceholder({ label }: { label: string }) {
  return (
    <Button variant="ghost" size="icon" aria-label={label} aria-busy="true" className="rail-item" />
  )
}

/**
 * The menu at the left edge (shell spec "Navigation rail"): agent switcher and
 * New session, the list of sessions and every page, and at the foot Search,
 * Settings and status. One item is marked: where the user is. An open pane is
 * not that, so it only shows in `aria-pressed`.
 */
export function Rail() {
  const newSession = useNewSession()
  const paneOpen = useShell((s) => s.paneOpen)
  const togglePane = useShell((s) => s.togglePane)
  const setPaletteOpen = useShell((s) => s.setPaletteOpen)
  const { pathname } = useLocation()
  const sessions = t('webShell.pageSessions')

  // In a window too low for every item the pages scroll: the marked one is in
  // sight. Only this box moves: `scrollIntoView` would move what is around it too.
  const pages = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const box = pages.current
    const item = box?.querySelector('[aria-current]')?.getBoundingClientRect()
    if (!box || !item) return
    const { top, bottom } = box.getBoundingClientRect()
    if (item.top < top + EDGE_PX) box.scrollTop += item.top - top - EDGE_PX
    else if (item.bottom > bottom - EDGE_PX) box.scrollTop += item.bottom - bottom + EDGE_PX
  }, [pathname])

  return (
    <nav aria-label={t('webShell.railLabel')} className="rail">
      <span aria-hidden className="shell-brand-mark" />
      <Suspense fallback={<MenuPlaceholder label={t('webShell.agentSwitcherLabel')} />}>
        <AgentSwitcher />
      </Suspense>
      <RailTip label={t('webShell.railNewSession')}>
        <Button
          variant="primary"
          size="icon"
          aria-label={t('webShell.railNewSession')}
          onClick={newSession}
          className="rail-new"
        >
          <Plus />
        </Button>
      </RailTip>
      <span aria-hidden className="rail-sep" />
      {/* Scrolls when the window is too low for every item (shell.css). */}
      <div ref={pages} className="rail-pages">
        <RailTip label={sessions}>
          <Button
            variant="ghost"
            size="icon"
            aria-label={sessions}
            aria-pressed={paneOpen}
            aria-current={atSessions(pathname) ? 'true' : undefined}
            onClick={togglePane}
            className="rail-item"
          >
            {atSessions(pathname) ? <RailMark /> : null}
            <MessagesSquare />
          </Button>
        </RailTip>
        {MENU_PAGES.map((page) =>
          page.id === 'inbox' ? (
            <InboxLink key={page.id} tip />
          ) : (
            <RailTip key={page.id} label={t(page.titleKey)}>
              <RailLink to={page.path} aria-label={t(page.titleKey)}>
                <page.icon aria-hidden />
              </RailLink>
            </RailTip>
          ),
        )}
      </div>
      <div className="rail-foot">
        <RailTip label={t('webShell.railSearch')}>
          <Button
            variant="ghost"
            size="icon"
            aria-label={t('webShell.railSearch')}
            onClick={() => setPaletteOpen(true)}
            className="rail-item"
          >
            <Search />
          </Button>
        </RailTip>
        <RailTip label={t('webShell.pageSettings')}>
          <RailLink to="/settings" aria-label={t('webShell.pageSettings')}>
            <Settings aria-hidden />
          </RailLink>
        </RailTip>
        <Suspense fallback={<MenuPlaceholder label={t('webShell.railStatus')} />}>
          <StatusMenu />
        </Suspense>
      </div>
    </nav>
  )
}
