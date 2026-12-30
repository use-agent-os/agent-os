import { Bell } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webShell'
import { useAttentionInbox } from '@/lib/useAttentionInbox'
import { SimpleTooltip } from '@/web/components/ui/tooltip'
import { RailLink } from './RailLink'

/**
 * Inbox with the attention badge (shell spec "Inbox attention badge"). The
 * badge sits in an absolutely positioned slot, so appearing or growing never
 * moves a rail button; an increase is announced politely.
 */
export function InboxButton({ onNavigate }: { onNavigate?: () => void }) {
  const { count, more } = useAttentionInbox()
  const previous = useRef(count)
  const [announcement, setAnnouncement] = useState('')

  useEffect(() => {
    if (count > previous.current) {
      setAnnouncement(
        more
          ? t('webShell.attentionAtLeast', { count })
          : tPlural('webShell.attentionAnnounce', count),
      )
    }
    previous.current = count
  }, [count, more])

  const label = more
    ? t('webShell.railInboxAtLeast', { count })
    : count > 0
      ? t('webShell.railInboxCount', { count })
      : t('webShell.railInbox')
  return (
    <>
      <SimpleTooltip label={t('webShell.railInbox')} side="right">
        <RailLink to="/inbox" onClick={onNavigate} aria-label={label}>
          <Bell aria-hidden />
          <span
            data-testid="inbox-badge"
            aria-hidden
            // Chrome in shell.css; visibility here so the slot never moves.
            className={`inbox-badge absolute ${count > 0 ? 'visible' : 'invisible'}`}
          >
            {count > 99 ? '99+' : count}
          </span>
        </RailLink>
      </SimpleTooltip>
      <span role="status" aria-live="polite" className="sr-only">
        {announcement}
      </span>
    </>
  )
}
