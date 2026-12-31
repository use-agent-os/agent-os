import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import { Button } from '@/web/components/ui/button'
import { answerRow } from '@/web/shell/answer-press'
import { Decisions } from '@/web/shell/RequestCard'
import { DECISIONS, useCanWrite, useTradingWrite, type DecisionKind } from './writes'

/**
 * Approve and Reject for one thing that waits for the owner. Nothing on any
 * connection but a paired browser's. The digest the row was drawn with goes
 * with the approval, so terms that changed since are refused, not signed.
 */
export function Decision({
  kind,
  id,
  digest,
  legs,
  card = false,
}: {
  kind: DecisionKind
  id: string
  digest?: string | null
  /** A batch: one approval or rejection answers every leg. */
  legs?: number
  /** On a request's card, laid out as its answers are (RequestCard). */
  card?: boolean
}) {
  const canWrite = useCanWrite()
  const write = useTradingWrite()
  if (!canWrite) return null
  const spec = DECISIONS[kind]
  const batch = (legs ?? 0) > 1
  const size = card ? 'md' : 'sm'
  const answers = [
    <Button
      key="approve"
      size={size}
      data-act="once"
      variant="primary"
      disabled={write.isPending}
      onClick={() =>
        write.mutate({
          method: spec.approve,
          params: { [spec.id]: id, ...(digest ? { approvalDigest: digest } : {}) },
          done: t('webTrading.approved'),
        })
      }
    >
      {batch ? t('webTrading.approveBatch', { count: legs ?? 0 }) : t('webTrading.approve')}
    </Button>,
    <Button
      key="reject"
      size={size}
      data-act="deny"
      variant="danger-soft"
      disabled={write.isPending}
      onClick={() =>
        write.mutate({
          method: spec.reject,
          params: { [spec.id]: id },
          done: t('webTrading.rejected'),
        })
      }
    >
      {batch ? t('webTrading.rejectBatch', { count: legs ?? 0 }) : t('webTrading.reject')}
    </Button>,
  ]
  return card ? (
    <Decisions data-testid="trd-decision">{answers}</Decisions>
  ) : (
    <div
      ref={answerRow}
      className="flex shrink-0 flex-wrap items-center gap-2"
      data-testid="trd-decision"
    >
      {answers}
    </div>
  )
}
