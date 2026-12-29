import { Bot, Laptop, Lock } from 'lucide-react'
import { useRpc } from '@/app/providers'
import { useConnection } from '@/stores/connection'
import { Button } from '~/components/ui/button'
import { t, type MessageKey } from '~/i18n'
import { useGateway } from '~/stores/gateway'
import { useSettings } from '~/stores/settings'
import { useUi } from '~/stores/ui'
import { CommandChip, StateScreen } from '~/views/workspace/parts'
import { GitHubLink } from './parts'

// Whether the gateway takes this app for its owner's, and what to do where it
// does not. The app has no way to unlock itself: it is the owner's by the secret
// of a gateway it started, by a token used from another machine, or by the key of
// a paired Mac. Without one of them no button is shown that would be refused.

/** Makes the web console the owner's, on the gateway's machine. */
const UNLOCK_COMMAND = 'agentos console --unlock'
const PAIR_GUIDE =
  'https://github.com/use-agent-os/agent-os/blob/main/docs/remote-access.md#paired-devices'

/** How the app came to this gateway, which decides why it proves nothing. */
type Reached = 'adopted' | 'managed' | 'external'

function useReached(): Reached {
  const mode = useSettings((s) => s.settings.gateway.mode)
  const pid = useGateway((s) => s.status.pid)
  if (mode === 'external') return 'external'
  return pid === null ? 'adopted' : 'managed'
}

const WHY: Record<Reached, { why: MessageKey; todo: MessageKey }> = {
  adopted: { why: 'github.locked.adopted', todo: 'github.locked.adopted.do' },
  managed: { why: 'github.locked.managed', todo: 'github.locked.managed.do' },
  external: { why: 'github.locked.external', todo: 'github.locked.external.do' },
}

function GatewaySettingsButton() {
  const openSettings = useUi((s) => s.openSettings)
  return <Button onClick={() => openSettings('gateway')}>{t('github.openGatewaySettings')}</Button>
}

/** Connect again: the only way out of a standing that lasts for the connection. */
export function ReconnectButton({ onPress }: { onPress?: () => void }) {
  const rpc = useRpc()
  const connected = useConnection((s) => s.state === 'connected')
  return (
    <Button
      variant="primary"
      aria-disabled={!connected || undefined}
      onClick={() => {
        if (!connected) return
        onPress?.()
        rpc.reconnect({ force: true })
      }}
    >
      {connected ? t('github.reconnect') : t('github.reconnecting')}
    </Button>
  )
}

/** Why this app cannot stop a ticket, and the ways out. */
export function LockedHelp() {
  const reached = useReached()
  const { why, todo } = WHY[reached]
  return (
    <>
      <p>{t(why)}</p>
      <p>
        {t(todo)}{' '}
        {reached === 'external' ? (
          <GitHubLink url={PAIR_GUIDE}>{t('github.locked.pairGuide')}</GitHubLink>
        ) : null}
      </p>
      {reached === 'external' ? null : <GatewaySettingsButton />}
      <p>{t('github.locked.console')}</p>
      <CommandChip command={UNLOCK_COMMAND} />
    </>
  )
}

/** In place of **Stop ticket** where it would be refused. */
export function Locked() {
  return (
    <div className="ghv-locked" role="note">
      <p className="ghv-locked__title">
        <Lock size={14} strokeWidth={1.75} aria-hidden />
        {t('github.locked.title')}
      </p>
      <LockedHelp />
    </div>
  )
}

/** The gateway holds this connection until the Mac is paired: it answers no read either. */
export function WaitingToBePaired() {
  return (
    <StateScreen
      icon={Laptop}
      tone="warn"
      title={t('github.enroll.title')}
      body={t('github.enroll.body')}
      actions={<GatewaySettingsButton />}
    />
  )
}

/** The gateway took the app for an agent's, which refuses reads as well. */
export function CommandWasRunning() {
  return (
    <StateScreen
      icon={Bot}
      tone="warn"
      title={t('github.busy.title')}
      body={t('github.busy.body')}
      actions={<ReconnectButton />}
    />
  )
}
