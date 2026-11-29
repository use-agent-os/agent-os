import { useGatewayConnected } from '@/lib/gateway-methods'
import { Unplug } from 'lucide-react'
import { t } from '~/i18n'
import { useGateway } from '~/stores/gateway'
import type { GatewayState } from '@shared/gateway'
import { StateScreen } from './parts'

/**
 * Why a workspace tab cannot reach the gateway: the supervisor's state when
 * the app runs the gateway and it is not running, else `disconnected` when
 * the connection itself is down (the only signal for a gateway the app did
 * not start, whose supervisor state is set once and never changes). Null
 * while the gateway is reachable, or while a drop is still inside the grace
 * period of a reconnect.
 */
export type WorkspaceOffline = Exclude<GatewayState, 'running'> | 'disconnected'

export function useWorkspaceOffline(): WorkspaceOffline | null {
  const gatewayState = useGateway((s) => s.status.state)
  const connected = useGatewayConnected()
  if (gatewayState !== 'running') return gatewayState
  return connected ? null : 'disconnected'
}

/** The whole tab while the gateway cannot be reached; both tabs show it the same way. */
export function OfflineScreen({ reason }: { reason: WorkspaceOffline }) {
  if (reason === 'disconnected') {
    return (
      <StateScreen
        icon={Unplug}
        title={t('workspace.offline.lost')}
        body={t('workspace.offline.lost.body')}
      />
    )
  }
  return (
    <StateScreen
      icon={Unplug}
      title={reason === 'starting' ? t('chat.waitingGateway') : t(`gateway.state.${reason}`)}
      body={t('workspace.offline.body')}
    />
  )
}
