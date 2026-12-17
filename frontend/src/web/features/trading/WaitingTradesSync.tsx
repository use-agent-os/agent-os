import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import { useRpc } from '@/app/providers'
import { createEventInvalidator } from '@/lib/event-invalidation'
import { useGatewayMethods } from '@/lib/gateway-methods'
import { useWaitingTrades, waitingDecisions } from '@/lib/waiting-trades'
import { useConnection } from '@/stores/connection'
import type { Order } from '@/views/trading/types'
import { read, WAITING_TRADES_KEY } from './data'

const LIST = 'trading.orders.list'

/** After these, what waits for the owner may have changed. */
const EVENTS = ['trading.approval.requested', 'trading.order.finished', 'trading.changed', '_hello']

/**
 * Keeps `useWaitingTrades` current on every page: the orders parked for the
 * owner, read on connect, again when the engine says something changed, and
 * once a minute in case an event was missed. A gateway whose engine is off
 * answers with an error: it is not polled, and the next connect asks again.
 */
export function WaitingTradesSync() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const connected = useConnection((s) => s.state === 'connected')
  const methods = useGatewayMethods()
  const { data } = useQuery<{ orders?: Order[] }>({
    queryKey: WAITING_TRADES_KEY,
    enabled: connected && (!methods || methods.includes(LIST)),
    // Up to the engine's cap, so one large multisend cannot hide the others.
    queryFn: () => read(rpc, LIST, { status: 'awaiting_approval', limit: 500 }),
    refetchInterval: (query) => (query.state.status === 'error' ? false : 60_000),
    retry: false,
  })

  useEffect(() => {
    const invalidator = createEventInvalidator(queryClient, WAITING_TRADES_KEY)
    const offs = EVENTS.map((event) => rpc.on(event, invalidator.notify))
    return () => {
      offs.forEach((off) => off())
      invalidator.dispose()
    }
  }, [rpc, queryClient])

  useEffect(() => {
    useWaitingTrades.setState({ items: waitingDecisions(data?.orders ?? []) })
  }, [data])
  useEffect(() => () => useWaitingTrades.setState({ items: [] }), [])

  return null
}
