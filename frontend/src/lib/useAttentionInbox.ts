/**
 * React side of the attention inbox: reads the approval monitor's store, the
 * pending questions, the gateway's unread activity (ended children, failed or
 * held-back scheduled runs), channel pairing requests, GitHub tickets that need
 * the owner, the runtime signals, MCP servers waiting for a sign-in and the
 * session-scoped dismissals, and memoises the merged list. Shared by the web
 * inbox view, the web nav badge, the truth badge and the desktop's attention
 * panel.
 *
 * Each input is a store, and the list is recomputed when one changes:
 * approvals are sourced from the approvals store (`useApprovals`) and refresh
 * when that store changes, however the approval service fills it; questions
 * from the question frames this connection receives; runtime issues from the
 * doctor report the runtime signals re-read on connect and every few ticks.
 * The hook adds no timer and does not depend on `state_version` revisions,
 * which today's gateway does not stamp on its frames.
 */
import { useMemo } from 'react'
import { useShallow } from 'zustand/react/shallow'
import { useApprovals } from '@/services/approval-monitor'
import { readableActivity, useActivityInbox } from '@/lib/activity-inbox'
import { useSetupPending } from '@/lib/useSetupPending'
import { useConnection } from '@/stores/connection'
import { attentionCount, buildAttentionItems, type AttentionItem } from '@/lib/attention-inbox'
import { useIntegrityAlerts } from '@/lib/integrity-alerts'
import { usePairingRequests, waitingPairingRequests } from '@/lib/pairing-requests'
import { usePendingQuestions } from '@/lib/pending-questions'
import {
  deriveRuntimeIssues,
  useDismissedIssues,
  useMcpSignIn,
  type IssueHost,
  type RuntimeIssue,
} from '@/lib/runtime-issues'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { useTradeApprovals } from '@/lib/trade-approvals'
import { useWaitingTickets } from '@/lib/waiting-tickets'

export interface AttentionHost extends IssueHost {
  /** A failed update the host tracks itself (the desktop's engine updater). */
  updateError?: string | null
}

export interface AttentionInbox {
  items: AttentionItem[]
  count: number
  /** The gateway has more GitHub tickets than it lists: *count* is "at least". */
  more: boolean
  issues: RuntimeIssue[]
}

/** Typed runtime issues for this host, before dismissals. */
export function useRuntimeIssues(host?: AttentionHost): RuntimeIssue[] {
  const rpcState = useConnection((s) => s.state)
  const signals = useRuntimeSignals(
    useShallow((s) => ({
      everConnected: s.everConnected,
      failedAttempts: s.failedAttempts,
      handshake: s.handshake,
      doctor: s.doctor,
      ready: s.ready,
      updateFailure: s.updateFailure,
      protocol: s.protocol,
    })),
  )
  const mcpSignIn = useMcpSignIn((s) => s.servers)
  const integrity = useIntegrityAlerts((s) => s.alerts)
  const canRestartGateway = host?.canRestartGateway ?? false
  const updateError = host?.updateError ?? null
  return useMemo(
    () =>
      deriveRuntimeIssues({
        rpcState,
        signals,
        host: { canRestartGateway },
        updateError,
        mcpSignIn,
        integrity,
      }),
    [rpcState, signals, canRestartGateway, updateError, mcpSignIn, integrity],
  )
}

export function useAttentionInbox(host?: AttentionHost): AttentionInbox {
  const approvals = useApprovals((s) => s.pending)
  const questions = usePendingQuestions((s) => s.items)
  const dismissed = useDismissedIssues((s) => s.ids)
  const setups = useSetupPending()
  const trades = useTradeApprovals((s) => s.items)
  const issues = useRuntimeIssues(host)
  const activityItems = useActivityInbox((s) => s.items)
  const hidden = useActivityInbox((s) => s.hidden)
  const pairingItems = usePairingRequests((s) => s.items)
  const pairingHidden = usePairingRequests((s) => s.hidden)
  const { tickets, more, held } = useWaitingTickets()
  return useMemo(() => {
    const activity = readableActivity({ items: activityItems, hidden })
    const pairings = waitingPairingRequests({ items: pairingItems, hidden: pairingHidden })
    const items = buildAttentionItems({
      approvals,
      questions,
      issues,
      dismissed,
      setups,
      trades,
      activity,
      pairings,
      tickets,
      held,
    })
    return { items, count: attentionCount(items), more, issues }
  }, [
    approvals,
    questions,
    issues,
    dismissed,
    setups,
    trades,
    activityItems,
    hidden,
    pairingItems,
    pairingHidden,
    tickets,
    held,
    more,
  ])
}
