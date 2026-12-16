import { t } from '@/i18n'
import '@/i18n/en/webSetup'
import { blockedBecause, gate, requireConnection, type Gate } from '@/lib/disabled-reason'
import { useUnlock } from '@/web/features/setup/UnlockApprovals'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'

/**
 * Writing agents needs the connection and, on a gateway that reports it, a
 * console that proved the operator: an unproved one may read them and is
 * refused the write (a setup proposal is how an agent asks).
 */
export function useWriteGate(): Gate {
  const connection = gate(requireConnection(useDisplayedConnection()))
  const { standing } = useUnlock()
  if (connection.disabled) return connection
  if (standing.known && !standing.proved) {
    return gate(blockedBecause(t('webSetup.editLockedAgents')))
  }
  return connection
}
