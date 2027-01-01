import { ArrowRight, ListOrdered } from 'lucide-react'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webTrading'
import {
  errorText,
  formatAmount,
  isAwaitingApproval,
  isOrderLive,
  shortHash,
} from '@/views/trading/logic'
import type { Order } from '@/views/trading/types'
import { Card, CardHeader } from '@/web/components/ui/card'
import { EmptyState, ErrorState, Skeleton } from '@/web/components/ui/states'
import { useOrders } from './data'
import { Decision } from './Decision'
import {
  Amount,
  ChainChip,
  EngineNote,
  ExplorerLink,
  formatWhen,
  initiatorLabel,
  kindLabel,
  Money,
  StatusBadge,
} from './parts'
import { clampSym, txUrl } from './safety'
import { useCanWrite } from './writes'

// Orders: what the engine is running or waiting on, then what finished. The
// standing orders that place some of them (DCA plans, price triggers,
// brackets) are in `AutomationsView`. On a paired browser, what waits for the
// owner can be approved or rejected here: the approval is signed with the
// passkey, after the sheet has shown the terms read back from the gateway.
// Without a paired browser an order waiting on approval only says so in words.

function OrderRow({ order }: { order: Order }) {
  const href = txUrl(order.chainId, order.txHash)
  const into = order.kind === 'send' || order.kind === 'revoke' ? null : order.tokenOut
  const note = order.note ?? order.reason
  return (
    <li className="trd-row trd-order" data-testid="trd-order">
      <div className="trd-order__main">
        <div className="trd-order__title">
          <span className="font-medium">{kindLabel(order.kind)}</span>
          <ChainChip chainId={order.chainId} />
          <StatusBadge status={order.status} />
        </div>
        <div className="trd-order__legs">
          <Amount text={formatAmount(order.amountIn)} />
          <span className="truncate">{clampSym(order.tokenIn.symbol)}</span>
          {into ? (
            <>
              <ArrowRight aria-hidden className="size-3.5 shrink-0 text-text-muted" />
              <Amount text={formatAmount(order.receivedOut ?? order.expectedOut)} />
              <span className="truncate">{clampSym(into.symbol)}</span>
            </>
          ) : null}
        </div>
        <EngineNote text={note} />
      </div>
      <div className="trd-order__side">
        <Money value={order.valueUsd} />
        <span className="trd-note">
          {initiatorLabel(order.initiator)} · {formatWhen(order.createdAt)}
        </span>
        {href ? (
          <ExplorerLink href={href} label={t('webTrading.openTx')}>
            <span className="trd-mono">{shortHash(order.txHash)}</span>
          </ExplorerLink>
        ) : null}
        {isAwaitingApproval(order) ? (
          <Decision
            kind="order"
            id={order.orderId}
            digest={order.approval?.digest}
            legs={order.batchId ? (order.approval?.legCount ?? 0) : 0}
          />
        ) : null}
      </div>
    </li>
  )
}

function OrderList({ title, orders }: { title: string; orders: Order[] }) {
  return (
    <Card asChild padding="none">
      <section aria-label={title}>
        <CardHeader title={title} className="px-box pt-5 pb-2" />
        {orders.length === 0 ? (
          <p className="trd-note px-box pb-4">{t('webTrading.noOpenOrders')}</p>
        ) : (
          <ul className="trd-rows">
            {orders.map((o) => (
              <OrderRow key={o.orderId} order={o} />
            ))}
          </ul>
        )}
      </section>
    </Card>
  )
}

export function OrdersView({ wallet }: { wallet: string | undefined }) {
  const query = useOrders(wallet, true)
  // An order waiting for approval has not finished: it can still execute.
  const isOpen = (o: Order) => isOrderLive(o) || isAwaitingApproval(o)
  const open = query.orders.filter(isOpen)
  const finished = query.orders.filter((o) => !isOpen(o))
  const awaiting = open.filter(isAwaitingApproval).length
  const canWrite = useCanWrite()

  let orders
  if (query.isError && !query.data)
    orders = (
      <ErrorState
        title={t('webTrading.errorTitle')}
        message={errorText(query.error)}
        onRetry={() => void query.refetch()}
      />
    )
  else if (query.isPending) orders = <Skeleton className="h-40 rounded-card" />
  else if (query.orders.length === 0)
    orders = (
      <EmptyState
        size="sm"
        icon={<ListOrdered />}
        title={t('webTrading.ordersEmpty')}
        description={t('webTrading.ordersEmptyBody')}
      />
    )
  else
    orders = (
      <>
        {awaiting > 0 ? (
          <p className="trd-callout" role="note">
            {tPlural(canWrite ? 'webTrading.awaitingHere' : 'webTrading.awaitingNote', awaiting, {
              count: awaiting,
            })}
          </p>
        ) : null}
        <OrderList title={t('webTrading.openOrders')} orders={open} />
        {finished.length > 0 ? (
          <OrderList title={t('webTrading.finishedOrders')} orders={finished} />
        ) : null}
      </>
    )

  return (
    <div className="flex flex-col gap-4" data-testid="trd-orders">
      {orders}
    </div>
  )
}
