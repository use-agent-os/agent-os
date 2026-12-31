import { useCallback, useRef } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webShell'
import { MorePage } from './MorePage'
import { useEscapeCloses, usePhonePage, usePhonePageFocus, type PhonePage } from './phone-page'
import { SessionList } from './SessionList'

/**
 * What the phone's bar opens above itself (shell spec "Mobile navigation"): the
 * list of sessions, or More. The page it covers stays as it was, out of reach.
 */
export function PhonePages() {
  const { page, close } = usePhonePage()
  const box = useRef<HTMLElement>(null)
  usePhonePageFocus(
    page,
    useCallback(() => box.current, []),
  )
  useEscapeCloses(
    page !== null,
    useCallback(() => close(), [close]),
  )
  if (!page) return null
  return (
    <section
      ref={box}
      tabIndex={-1}
      aria-label={t(TITLES[page])}
      className="phone-page anim-fade-in outline-none"
    >
      {page === 'sessions' ? <SessionList phone /> : <MorePage />}
    </section>
  )
}

const TITLES = {
  sessions: 'webShell.listPaneLabel',
  more: 'webShell.railMore',
} as const satisfies Record<PhonePage, string>
