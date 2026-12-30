import { Bot, Laptop, Lock } from 'lucide-react'
import { useRpc } from '@/app/providers'
import { useConnection } from '@/stores/connection'
import { enrollToast } from '~/app/GatewayProviders'
import { Button } from '~/components/ui/button'
import { t, type MessageKey } from '~/i18n'
import { useDeviceAccess, type DeviceHold } from '~/stores/device-access'
import { useGateway } from '~/stores/gateway'
import { useSettings } from '~/stores/settings'
import { useUi } from '~/stores/ui'
import { isLocalGatewayHost } from '~/views/settings/logic'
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

/**
 * How the app came to this gateway, which decides what else would help. *local*: External
 * mode at an address of this Mac, where a gateway runs here or a tunnel ends. From there
 * no Mac can be paired, so that is not offered.
 */
type Reached = 'adopted' | 'managed' | 'local' | 'external'

function useReached(): Reached {
  const { mode, host } = useSettings((s) => s.settings.gateway)
  const pid = useGateway((s) => s.status.pid)
  if (mode === 'external') return isLocalGatewayHost(host) ? 'local' : 'external'
  return pid === null ? 'adopted' : 'managed'
}

const ELSE: Record<Reached, MessageKey> = {
  adopted: 'github.locked.adopted',
  managed: 'github.locked.managed',
  local: 'github.locked.local',
  external: 'github.locked.pair',
}

/** What the app wanted to do: end a ticket, or decide on a change. */
export type Asked = 'stop' | 'decide'

export const LOCKED_TITLE: Record<Asked, MessageKey> = {
  stop: 'github.locked.title',
  decide: 'github.locked.title.decide',
}
const IN_CONSOLE: Record<Asked, MessageKey> = {
  stop: 'github.locked.console',
  decide: 'github.locked.console.decide',
}

function GatewaySettingsButton({ onPress }: { onPress?: () => void }) {
  const openSettings = useUi((s) => s.openSettings)
  return (
    <Button
      onClick={() => {
        onPress?.()
        openSettings('gateway')
      }}
    >
      {t('github.openGatewaySettings')}
    </Button>
  )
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

/**
 * Why this app cannot do it, the way that helps on every gateway, and the other one.
 * *onLeave*: it leads away from the dialog this stands in.
 */
export function LockedHelp({ to, onLeave }: { to: Asked; onLeave?: () => void }) {
  const reached = useReached()
  return (
    <>
      <p>{t('github.locked.why')}</p>
      <p>{t(IN_CONSOLE[to])}</p>
      <CommandChip command={UNLOCK_COMMAND} />
      <p>
        {t(ELSE[reached])}{' '}
        {reached === 'external' ? (
          <GitHubLink url={PAIR_GUIDE}>{t('github.locked.pairGuide')}</GitHubLink>
        ) : null}
      </p>
      {reached === 'external' ? null : <GatewaySettingsButton onPress={onLeave} />}
    </>
  )
}

/** In place of a button that would be refused. */
export function Locked({ to }: { to: Asked }) {
  return (
    <div className="ghv-locked" role="note">
      <p className="ghv-locked__title">
        <Lock size={14} strokeWidth={1.75} aria-hidden />
        {t(LOCKED_TITLE[to])}
      </p>
      <LockedHelp to={to} />
    </div>
  )
}

/** What the gateway wants of a Mac whose connection it holds. */
function heldTitle(hold: DeviceHold | null): MessageKey {
  if (hold === 'not_confirmed') return 'settings.devices.confirm.title'
  return hold === 'rejected' || hold === 'host_mismatch'
    ? 'github.enroll.title.refused'
    : 'github.enroll.title'
}

/** The gateway holds this connection for its device's key: it answers no read either. */
export function WaitingToBePaired() {
  const hold = useDeviceAccess((s) => s.hold)
  return (
    <StateScreen
      icon={Laptop}
      tone="warn"
      title={t(heldTitle(hold))}
      // In the words of the app's own message about it.
      body={`${t(enrollToast(hold))} ${t('github.enroll.rest')}`}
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
