import { ArrowLeftRight } from 'lucide-react'
import { lazy, Suspense, useMemo } from 'react'
import { tPlural } from '@/i18n'
import '@/i18n/en/webChat'
import { tradeApprovalKey, useTradeApprovals } from '@/lib/trade-approvals'
import '@/web/styles/chat-thread.css'

// Most chats never trade: the card and the trading styles load with the first one that waits.
const TradeApprovalCard = lazy(async () => ({
  default: (await import('@/web/features/trading/TradeApprovalCard')).TradeApprovalCard,
}))

/**
 * What this chat's agent asked the trading engine for that waits for the owner
 * (an order, a DCA plan, a trigger, a bracket), docked above the composer like
 * its approvals. The rest are in the Inbox.
 */
export function TradeDock({ sessionKey }: { sessionKey: string }) {
  const waiting = useTradeApprovals((s) => s.items)
  const approvals = useMemo(
    () => waiting.filter((o) => o.sessionKey === sessionKey),
    [waiting, sessionKey],
  )
  if (approvals.length === 0) return null
  const title = tPlural('webChat.tradeDockTitle', approvals.length)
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
          {/* One ask can park one per wallet: the transcript keeps its room. */}
          <ul
            role="list"
            className="scroll-contained flex max-h-[55dvh] flex-col gap-1.5 overflow-y-auto sm:max-h-[45dvh]"
          >
            {approvals.map((approval) => (
              <TradeApprovalCard key={tradeApprovalKey(approval)} approval={approval} />
            ))}
          </ul>
        </Suspense>
      </section>
    </div>
  )
}
