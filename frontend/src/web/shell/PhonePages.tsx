import { useCallback, useRef, useState, type RefObject } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webShell'
import { useEntrance } from '@/web/motion/motion-state'
import { MorePage } from './MorePage'
import { usePhonePage, usePhonePageFocus, type PhonePage } from './phone-page'
import { SessionList } from './SessionList'

/**
 * What the phone's bar opens above itself (shell spec "Mobile navigation"): the
 * list of sessions, or More. The page it covers stays as it was, out of reach.
 *
 * Opening and closing are entrances, of this page and of the one it covered: what goes
 * is gone at once, so the words of two pages never show through each other.
 */
export function PhonePages() {
  const { page } = usePhonePage()
  const box = useRef<HTMLElement>(null)
  const [opened, setOpened] = useState(false)
  if (page && !opened) setOpened(true)
  usePhonePageFocus(
    page,
    useCallback(() => box.current, []),
  )
  if (page) return <Page key={page} box={box} page={page} />
  return opened ? <Uncovered /> : null
}

function Page({ page, box }: { page: PhonePage; box: RefObject<HTMLElement | null> }) {
  useEntrance('phonePage', box)
  return (
    <section
      ref={box}
      tabIndex={-1}
      aria-label={t(TITLES[page])}
      className="phone-page outline-none"
    >
      {page === 'sessions' ? <SessionList phone /> : <MorePage />}
    </section>
  )
}

/** Drawn when the last phone page has closed: the page under it comes back. */
function Uncovered() {
  useEntrance('page', 'main-content')
  return null
}

const TITLES = {
  sessions: 'webShell.listPaneLabel',
  more: 'webShell.railMore',
} as const satisfies Record<PhonePage, string>
