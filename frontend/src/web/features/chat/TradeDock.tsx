import { ArrowLeftRight } from 'lucide-react'
import { lazy, Suspense, useMemo } from 'react'
import { tPlural } from '@/i18n'
import '@/i18n/en/webChat'
import { tradeDecisionId, useWaitingTrades } from '@/lib/waiting-trades'
import '@/web/styles/chat-thread.css'

// Most chats never trade: the card and the trading styles load with the first order.
const TradeOrderCard = lazy(async () => ({
  default: (await import('@/web/features/trading/TradeOrderCard')).TradeOrderCard,
}))

/**
 * Trade orders this chat placed that wait for the owner, docked above the
 * composer like its approvals. The rest are in the Inbox.
 */
export function TradeDock({ sessionKey }: { sessionKey: string }) {
  const waiting = useWaitingTrades((s) => s.items)
  const orders = useMemo(
    () => waiting.filter((o) => o.sessionKey === sessionKey),
    [waiting, sessionKey],
  )
  if (orders.length === 0) return null
  const title = tPlural('webChat.tradeDockTitle', orders.length)
  return (
    <div className="chat-column mb-3">
      <section aria-label={title} className="chat-approval anim-enter">
        <p className="chat-approval-title" aria-hidden>
          <span className="chat-approval-icon">
            <ArrowLeftRight />
          </span>
          <span className="min-w-0 flex-1 truncate">{title}</span>
          <span className="status-dot motion-status size-1.5" data-live />
        </p>
        <Suspense fallback={null}>
          {/* One ask can park an order per wallet: the transcript keeps its room. */}
          <ul
            role="list"
            className="scroll-contained flex max-h-[45dvh] flex-col gap-1.5 overflow-y-auto"
          >
            {orders.map((order) => (
              <TradeOrderCard key={tradeDecisionId(order)} order={order} />
            ))}
          </ul>
        </Suspense>
      </section>
    </div>
  )
}
