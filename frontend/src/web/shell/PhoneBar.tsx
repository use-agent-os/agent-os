import { House, Menu, MessagesSquare, Plus } from 'lucide-react'
import type { ComponentProps, MouseEvent } from 'react'
import { useLocation } from 'react-router'
import { t } from '@/i18n'
import '@/i18n/en/webShell'
import { Button } from '@/web/components/ui/button'
import { InboxLink } from './InboxLink'
import { atPath, atSessions, MENU_PAGES } from './pages'
import { phonePageButton, useNewSession, usePhonePage, type PhonePage } from './phone-page'
import { RailLink, RailMark } from './RailLink'

function BarButton({
  label,
  children,
  ...props
}: { label: string } & ComponentProps<typeof Button>) {
  return (
    <Button variant="ghost" size="icon" aria-label={label} className="rail-item" {...props}>
      {props['aria-current'] ? <RailMark of="phone-bar" /> : null}
      {children}
    </Button>
  )
}

/** The bar's item for a route: its own, or the page it is reached from. None for an unknown one. */
function itemOf(pathname: string): string | null {
  if (atSessions(pathname)) return 'sessions'
  for (const path of ['/home', '/inbox']) if (atPath(pathname, path)) return path
  const paths = [...MENU_PAGES.map((page) => page.path), '/settings']
  return paths.some((path) => atPath(pathname, path)) ? 'more' : null
}

/**
 * The phone's menu: a flat bar under the page, not over it. Sessions and More
 * open a page above it (PhonePages.tsx); the item of what is shown is marked.
 */
export function PhoneBar({ hidden }: { hidden: boolean }) {
  const { pathname } = useLocation()
  const { page, toggle, onChoose } = usePhonePage()
  const newSession = useNewSession()
  const here = page ?? itemOf(pathname)
  const opens = (id: PhonePage) => ({
    ...phonePageButton(id),
    'aria-expanded': page === id,
    'aria-current': here === id ? ('true' as const) : undefined,
    onClick: () => toggle(id),
  })
  const link = (path: string) => ({
    menu: 'phone-bar' as const,
    current: here === path,
    replace: page !== null,
    onClick: (event: MouseEvent) => onChoose(event, path),
  })

  return (
    <nav aria-label={t('webShell.railLabel')} className="phone-bar" hidden={hidden}>
      <BarButton label={t('webShell.pageSessions')} {...opens('sessions')}>
        <MessagesSquare />
      </BarButton>
      <RailLink to="/home" aria-label={t('webShell.pageHome')} {...link('/home')}>
        <House aria-hidden />
      </RailLink>
      <BarButton label={t('webShell.railNewSession')} data-new onClick={newSession}>
        <Plus />
      </BarButton>
      <InboxLink {...link('/inbox')} />
      <BarButton label={t('webShell.railMore')} {...opens('more')}>
        <Menu />
      </BarButton>
    </nav>
  )
}
