import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import { useRpc } from '@/app/providers'
import { noteRead, noteReadError, onAttentionRefresh } from '@/lib/attention-reads'
import { createEventInvalidator } from '@/lib/event-invalidation'
import { useGatewayMethods } from '@/lib/gateway-methods'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { useTradeApprovals, type TradeApproval } from '@/lib/trade-approvals'
import { useConnection } from '@/stores/connection'
import { read, TRADE_APPROVALS_KEY } from './data'

const LIST = 'trading.approvals.list'

/** After these, what waits for the owner may have changed. The engine sends
 *  `trading.changed` for a proposed plan, trigger or bracket as for an order. */
const EVENTS = ['trading.approval.requested', 'trading.order.finished', 'trading.changed', '_hello']

/**
 * Keeps `useTradeApprovals` current on every page: everything the engine
 * holds for the owner, read on connect, again when the engine says something
 * changed, and once a minute in case an event was missed. A gateway whose
 * engine is off answers with an error: it is not polled, and the next
 * connect asks again.
 */
export function TradeApprovalsSync() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const connected = useConnection((s) => s.state === 'connected')
  const connectedAt = useRuntimeSignals((s) => s.connectedAt)
  const methods = useGatewayMethods()
  const offered = !methods || methods.includes(LIST)
  const { data, dataUpdatedAt, error, errorUpdatedAt } = useQuery<{ approvals?: TradeApproval[] }>({
    queryKey: TRADE_APPROVALS_KEY,
    enabled: connected && offered,
    queryFn: () => read(rpc, LIST),
    refetchInterval: (query) => (query.state.status === 'error' ? false : 60_000),
    retry: false,
  })

  useEffect(() => {
    const invalidator = createEventInvalidator(queryClient, TRADE_APPROVALS_KEY)
    const offs = EVENTS.map((event) => rpc.on(event, invalidator.notify))
    return () => {
      offs.forEach((off) => off())
      invalidator.dispose()
    }
  }, [rpc, queryClient])

  useEffect(() => {
    useTradeApprovals.setState({ items: data?.approvals ?? [] })
  }, [data])
  // After the store is filled. A dropped socket rejects its calls, so an
  // answer that landed on this connection was also asked on it.
  useEffect(() => {
    if (connected && !offered) noteRead('trades', Date.now())
    else if (error) noteReadError('trades', errorUpdatedAt, error)
    else if (dataUpdatedAt) noteRead('trades', dataUpdatedAt)
  }, [connected, connectedAt, offered, dataUpdatedAt, error, errorUpdatedAt])
  useEffect(
    () =>
      onAttentionRefresh('trades', () =>
        queryClient.refetchQueries({ queryKey: TRADE_APPROVALS_KEY }),
      ),
    [queryClient],
  )
  useEffect(() => () => useTradeApprovals.setState({ items: [] }), [])

  return null
}
