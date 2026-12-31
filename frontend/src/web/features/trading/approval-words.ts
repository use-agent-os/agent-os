import { t } from '@/i18n'
import type { MessageKey } from '@/i18n/types'
import '@/i18n/en/webTrading'
import type { TradeApproval } from '@/lib/trade-approvals'
import { formatAmount } from '@/views/trading/logic'
import { isLpKind, type Order } from '@/views/trading/types'
import { automationPlan, TYPE_KEY, type Automation } from './automation-facts'
import { kindLabel } from './parts'
import { clampSym, clampText } from './safety'
import { DECISIONS } from './writes'

// What each kind of waiting decision is called, and its one-line summary.

type Mask = (text: string) => string

/** False for a kind a newer gateway lists and this console does not know yet. */
export function canDecide(approval: Pick<TradeApproval, 'kind'>): boolean {
  return Object.hasOwn(DECISIONS, approval.kind)
}

/** The standing order behind a decision; null for an order, or an unknown kind. */
export function automationOf(approval: TradeApproval): Automation | null {
  if (approval.kind === 'order' || !canDecide(approval)) return null
  return { type: approval.kind, item: approval.item } as Automation
}

export function approvalTitle(approval: TradeApproval): string {
  if (approval.kind === 'order') return kindLabel(approval.item.kind)
  const automation = automationOf(approval)
  return automation ? t(TYPE_KEY[automation.type]) : clampText(approval.kind, 24)
}

const WANTS: Record<string, MessageKey> = {
  swap: 'webTrading.askSwap',
  bridge: 'webTrading.askBridge',
  send: 'webTrading.askSend',
  revoke: 'webTrading.askRevoke',
  lp_add: 'webTrading.askLpAdd',
  lp_remove: 'webTrading.askLpRemove',
  lp_collect: 'webTrading.askLpCollect',
  dca: 'webTrading.askDca',
  trigger: 'webTrading.askTrigger',
  alert: 'webTrading.askAlert',
  bracket: 'webTrading.askBracket',
}

/** What the agent wants, for the head of the card; a kind unknown here is only "a decision". */
export function tradeSentence(approval: TradeApproval): MessageKey {
  const automation = automationOf(approval)
  const kind =
    approval.kind === 'order'
      ? approval.item.kind
      : automation?.type === 'trigger' && automation.item.kind === 'alert'
        ? 'alert'
        : approval.kind
  return (kind && Object.hasOwn(WANTS, kind) && WANTS[kind]) || 'webTrading.askTrade'
}

/** "PEPE / WETH · 1% · #48213": what a liquidity order acts on. */
export function lpPositionLine(order: Order): string {
  const plan = order.plan
  const id = order.tokenId || plan?.tokenId
  return [
    `${clampSym(plan?.token.symbol ?? order.tokenIn.symbol)} / ${clampSym(
      plan?.quote.symbol ?? order.tokenOut.symbol,
    )}`,
    clampText(plan?.pool.feePct ?? '', 12),
    id ? `#${clampText(id, 24)}` : t('webTrading.cardNewPosition'),
  ]
    .filter(Boolean)
    .join(' · ')
}

/** One line for a list row, with its amounts through `mask`. */
export function approvalLine(approval: TradeApproval, mask: Mask): string {
  const automation = automationOf(approval)
  if (automation)
    return `${clampSym(automation.item.token.symbol)} · ${automationPlan(automation, mask)}`
  if (approval.kind !== 'order') return ''
  const order = approval.item
  // An LP order's `amountIn` is the position's raw liquidity, not a token amount.
  if (isLpKind(order.kind)) return lpPositionLine(order)
  const amount = approval.legs > 1 ? (order.approval?.total ?? null) : order.amountIn
  const into =
    order.kind === 'send' || order.kind === 'revoke' || order.expectedOut === null
      ? ''
      : ` → ${clampSym(order.tokenOut.symbol)}`
  const sum = amount === null ? '' : `${mask(formatAmount(amount))} `
  return `${sum}${clampSym(order.tokenIn.symbol)}${into}`
}
