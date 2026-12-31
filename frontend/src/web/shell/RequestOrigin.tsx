import { useQuery } from '@tanstack/react-query'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webShell'
import { clip } from './request-words'
import { fetchSessions, SESSIONS_QUERY_KEY } from './session-data'
import { keyLabel, sessionChannel, sessionTitle } from './session-list'

const NAMES: Record<string, string> = {
  github: 'GitHub',
  msteams: 'MS Teams',
  whatsapp: 'WhatsApp',
}

function channelName(channel: string): string {
  if (channel === 'webchat') return t('webShell.originWebchat')
  const name = clip(channel, 24)
  return Object.hasOwn(NAMES, channel)
    ? NAMES[channel]!
    : name.charAt(0).toUpperCase() + name.slice(1)
}

/**
 * Where a request of another session comes from, in one quiet line: its channel and
 * its title, or what its key says while the console does not know it.
 */
export function RequestOrigin({ sessionKey }: { sessionKey: string }) {
  const rpc = useRpc()
  // What the session list has read. This line asks for nothing itself.
  const { data } = useQuery({
    queryKey: SESSIONS_QUERY_KEY,
    queryFn: () => fetchSessions(rpc),
    enabled: false,
  })
  const row = data?.rows.find((r) => r.key === sessionKey)
  const channel = sessionChannel(row ?? { key: sessionKey })
  const label = keyLabel(sessionKey)
  const title = row
    ? sessionTitle(row)
    : label.startsWith(`${channel} · `)
      ? label.slice(channel.length + 3)
      : label
  return (
    <p className="req-note req-origin" title={sessionKey}>
      {t('webShell.askedFrom', { channel: channelName(channel), title: clip(title, 120) })}
    </p>
  )
}
