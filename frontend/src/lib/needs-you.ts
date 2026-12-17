/**
 * The sessions that wait on the operator right now: a pending approval raised
 * in them, a trade or automation they proposed that waits for approval, or an
 * `ask_user` question they end on. The session tree marks them with the "needs you" glyph (views/activity/StatusGlyph.tsx).
 */
import { useMemo } from 'react'
import { usePendingQuestions } from '@/lib/pending-questions'
import { useTradeApprovals } from '@/lib/trade-approvals'
import { useApprovals } from '@/services/approval-monitor'

export function needsYouSessions(
  approvals: readonly { sessionKey?: string | null }[],
  questions: readonly { sessionKey: string }[],
  trades: readonly { sessionKey?: string | null }[] = [],
): Set<string> {
  const keys = new Set<string>()
  for (const approval of approvals) if (approval.sessionKey) keys.add(approval.sessionKey)
  for (const question of questions) keys.add(question.sessionKey)
  for (const trade of trades) if (trade.sessionKey) keys.add(trade.sessionKey)
  return keys
}

export function useNeedsYouSessions(): Set<string> {
  const approvals = useApprovals((s) => s.pending)
  const questions = usePendingQuestions((s) => s.items)
  const trades = useTradeApprovals((s) => s.items)
  return useMemo(
    () => needsYouSessions(approvals, questions, trades),
    [approvals, questions, trades],
  )
}
