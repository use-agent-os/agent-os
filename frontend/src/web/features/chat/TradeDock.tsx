import { lazy, Suspense, useMemo } from 'react'
import { tPlural } from '@/i18n'
import '@/i18n/en/webChat'
import { tradeApprovalKey, useTradeApprovals } from '@/lib/trade-approvals'
import { useSteady } from '@/web/motion/Steady'

// Most chats never trade: the card and the trading styles load with the first one that waits.
const TradeApprovalCard = lazy(async () => ({
  default: (await import('@/web/features/trading/TradeApprovalCard')).TradeApprovalCard,
}))

/**
 * What this chat's agent asked the trading engine for that waits for the owner
 * (an order, a DCA plan, a trigger, a bracket), on the composer's panel like its
 * approvals. The rest are in the Inbox.
 */
export function TradeDock({ sessionKey }: { sessionKey: string }) {
  const waiting = useTradeApprovals((s) => s.items)
  const approvals = useMemo(
    () => waiting.filter((o) => o.sessionKey === sessionKey),
    [waiting, sessionKey],
  )
  useSteady(approvals.length > 0)
  if (approvals.length === 0) return null
  const title = tPlural('webChat.tradeDockTitle', approvals.length)
  return (
    <section aria-label={title} className="anim-fade-in">
      <Suspense fallback={null}>
        <ul role="list">
          {approvals.map((approval) => (
            <TradeApprovalCard key={tradeApprovalKey(approval)} approval={approval} />
          ))}
        </ul>
      </Suspense>
    </section>
  )
}
