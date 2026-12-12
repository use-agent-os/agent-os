import { useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'
import { useRpc } from '@/app/providers'
import type { AgentEntry } from '@/views/sessions/logic'
import { useConnection } from '@/stores/connection'
import { TRADING_AGENT_ID } from '~/views/trading/desk/agent'

interface AgentsList {
  agents?: AgentEntry[]
}

/**
 * Registry agents for chat and jobs.
 * The desk's `trading` agent is the desktop's own, not a choice to offer.
 */
export function useAgents(): AgentEntry[] {
  const rpc = useRpc()
  const connected = useConnection((s) => s.state === 'connected')
  const query = useQuery<AgentsList>({
    queryKey: ['agents'],
    enabled: connected,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<AgentsList>('agents.list', {})
    },
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  })
  return useMemo(
    () => (query.data?.agents ?? []).filter((a) => a.id && a.id !== TRADING_AGENT_ID),
    [query.data],
  )
}

export function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}
