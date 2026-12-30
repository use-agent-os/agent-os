import { useEffect, useMemo, useRef, useState } from 'react'
import { t } from '~/i18n'
import type { Bracket, Mandate, Order, Trigger, Wallet } from '../types'
import { ApprovalCard } from './ApprovalCard'
import { BracketCard } from './BracketCard'
import { groupAsks } from './desk-logic'
import { MandateCard } from './MandateCard'
import { TriggerCard } from './TriggerCard'
import { useAsksAnchor } from './useAsksAnchor'

const NO_MANDATES: Mandate[] = []
const NO_TRIGGERS: Trigger[] = []
const NO_BRACKETS: Bracket[] = []

/**
 * Where the agent's asks dock: between the transcript and the composer, at
 * the point of cause. Height-bounded so a queue of asks can never push the
 * composer off-screen; the region scrolls inside. A card that settles stays
 * for a while as a one-line stamp so the outcome is read where the ask was.
 * The legs of a multisend are one ask and one card. A bracket waiting for
 * approval comes first (one decision arms both its legs), then a price
 * trigger, then a DCA mandate: one decision there arms (or starts) every
 * order after it.
 */
export function ApprovalsRegion({
  pending,
  settled,
  wallets,
  deciding,
  onApprove,
  onReject,
  focusOrderId,
  onDismiss,
  recurringOrderId = null,
  onMakeRecurring,
  mandates = NO_MANDATES,
  mandateDeciding = null,
  onApproveMandate,
  onRejectMandate,
  triggers = NO_TRIGGERS,
  triggerDeciding = null,
  onApproveTrigger,
  onRejectTrigger,
  brackets = NO_BRACKETS,
  bracketDeciding = null,
  onApproveBracket,
  onRejectBracket,
}: {
  pending: Order[]
  settled: Order[]
  wallets: readonly Wallet[]
  deciding: string | null
  /** The card's lead order and its legs; may return the decision's promise. */
  onApprove: (order: Order, legs?: readonly Order[]) => void | Promise<unknown>
  onReject: (order: Order, reason: string) => void
  /** From a notification: scroll this order's card into view. */
  focusOrderId: string | null
  /** Close a settled stamp before its own clock runs out. */
  onDismiss?: (orderId: string) => void
  /** The one settled swap whose receipt offers "Make it recurring". */
  recurringOrderId?: string | null
  onMakeRecurring?: (order: Order) => void
  /** DCA mandates awaiting the operator (docs/dca.md), shown above the orders. */
  mandates?: Mandate[]
  /** The mandate with a decision in flight. */
  mandateDeciding?: string | null
  onApproveMandate?: (m: Mandate) => void
  onRejectMandate?: (m: Mandate) => void
  /** Price triggers awaiting the operator (docs/triggers.md), shown above the mandates. */
  triggers?: Trigger[]
  /** The trigger with a decision in flight. */
  triggerDeciding?: string | null
  onApproveTrigger?: (tr: Trigger) => void
  onRejectTrigger?: (tr: Trigger) => void
  /** Brackets awaiting the operator (docs/brackets.md), shown above the triggers. */
  brackets?: Bracket[]
  /** The bracket with a decision in flight. */
  bracketDeciding?: string | null
  onApproveBracket?: (b: Bracket) => void
  onRejectBracket?: (b: Bracket) => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const asks = useMemo(() => groupAsks(pending), [pending])
  const stamps = useMemo(() => groupAsks(settled), [settled])
  // Reject gets focus once, on the first card that appears — never on every render.
  const [firstSeen, setFirstSeen] = useState<string | null>(null)
  const first = asks[0]?.lead.orderId ?? null
  if (first && first !== firstSeen) setFirstSeen(first)

  useEffect(() => {
    if (!focusOrderId) return
    // The focused order may be any leg; its card is keyed by the batch's lead.
    const ask = asks.find((a) => a.orders.some((o) => o.orderId === focusOrderId))
    const target = ask?.lead.orderId ?? focusOrderId
    const el = ref.current?.querySelector<HTMLElement>(`[data-order="${target}"]`)
    el?.scrollIntoView({ block: 'nearest' })
  }, [focusOrderId, asks])

  const shown =
    asks.length > 0 ||
    stamps.length > 0 ||
    mandates.length > 0 ||
    triggers.length > 0 ||
    brackets.length > 0
  // Docking takes its room from the transcript's foot; give the reader it back.
  useAsksAnchor(ref, shown)

  if (!shown) return null
  return (
    <div
      ref={ref}
      className="trd-asks"
      role="region"
      aria-label={t('trading.card.region')}
      data-testid="approvals-region"
    >
      {brackets.map((b, i) => (
        <BracketCard
          key={b.id}
          bracket={b}
          wallets={wallets}
          deciding={bracketDeciding === b.id}
          onApprove={(x) => onApproveBracket?.(x)}
          onReject={(x) => onRejectBracket?.(x)}
          // The first ask on screen takes focus once, on its least destructive button.
          focusOnMount={i === 0 && asks.length === 0}
        />
      ))}
      {triggers.map((tr, i) => (
        <TriggerCard
          key={tr.id}
          trigger={tr}
          wallets={wallets}
          deciding={triggerDeciding === tr.id}
          onApprove={(x) => onApproveTrigger?.(x)}
          onReject={(x) => onRejectTrigger?.(x)}
          // The first ask on screen takes focus once, on its least destructive button.
          focusOnMount={i === 0 && asks.length === 0 && brackets.length === 0}
        />
      ))}
      {mandates.map((m, i) => (
        <MandateCard
          key={m.id}
          mandate={m}
          wallets={wallets}
          deciding={mandateDeciding === m.id}
          onApprove={(x) => onApproveMandate?.(x)}
          onReject={(x) => onRejectMandate?.(x)}
          // The first ask on screen takes focus once, on its least destructive button.
          focusOnMount={
            i === 0 && asks.length === 0 && triggers.length === 0 && brackets.length === 0
          }
        />
      ))}
      {asks.map((ask) => (
        <ApprovalCard
          key={ask.key}
          order={ask.lead}
          legs={ask.orders}
          wallets={wallets}
          deciding={ask.orders.some((o) => deciding === o.orderId)}
          onApprove={onApprove}
          onReject={onReject}
          focusOnMount={
            ask.lead.orderId === firstSeen || ask.orders.some((o) => o.orderId === focusOrderId)
          }
        />
      ))}
      {stamps.map((ask) => (
        <div key={ask.key} className="trd-asks__stamp" data-testid="approval-stamp">
          <ApprovalCard
            order={ask.lead}
            legs={ask.orders}
            wallets={wallets}
            deciding={false}
            onApprove={() => {}}
            onReject={() => {}}
            focusOnMount={false}
            onMakeRecurring={
              onMakeRecurring && ask.lead.orderId === recurringOrderId
                ? () => onMakeRecurring(ask.lead)
                : undefined
            }
            onDismiss={
              onDismiss ? () => ask.orders.forEach((o) => onDismiss(o.orderId)) : undefined
            }
          />
        </div>
      ))}
    </div>
  )
}
