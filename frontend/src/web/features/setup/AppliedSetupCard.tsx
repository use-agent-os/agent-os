import { CheckCircle2, Lock, RotateCcw, Undo2 } from 'lucide-react'
import { useEffect, useId, useState } from 'react'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webSetup'
import {
  autoApplied,
  canUndo,
  diffEntries,
  keptWorkspaces,
  revertConflicts,
} from '@/lib/setup-proposals'
import { useSetupProposals, type SetupProposal } from '@/lib/setup-proposals-store'
import { ensureProposal, rpcErrorCode, undoProposal } from '@/lib/setup-sync'
import { Badge } from '@/web/components/ui/badge'
import { Button } from '@/web/components/ui/button'
import { SubagentAvatar } from '@/web/features/chat/panels/session/SubagentAvatar'
import { answerRow } from '@/web/shell/answer-press'
import '@/web/styles/setup-proposal.css'
import { DiffView, RestartBanner } from './SetupProposalCard'
import { UnlockApprovalsButton, useUnlock } from './unlock'

/** Whether this proposal reads as "applied at once" (or its undo), not as a request to decide. */
export function isAppliedCard(proposal: SetupProposal): boolean {
  return (
    proposal.status === 'applied' &&
    (autoApplied(proposal) !== null ||
      ((proposal.kind ?? 'proposal') === 'revert' && proposal.decidedBy !== null))
  )
}

function whereLabel(origin: string | null): string {
  switch (origin) {
    case 'desktop':
      return t('webSetup.whereDesktop')
    case 'cli':
      return t('webSetup.whereCli')
    case 'channel_dm':
      return t('webSetup.whereChannel')
    default:
      return t('webSetup.whereConsole')
  }
}

/** The undo's refusal as a sentence the operator can act on. */
function undoRefusal(error: unknown): { text: string; conflicts: string[] } {
  const code = rpcErrorCode(error)
  if (code === 'setup.revert_conflict') {
    return { text: t('webSetup.undoConflictBody'), conflicts: revertConflicts(error) }
  }
  if (code === 'setup.not_revertable' || code === 'setup.already_reverted') {
    return { text: t('webSetup.undoNotRevertable'), conflicts: [] }
  }
  if (code === 'setup.operator_required') return { text: t('webSetup.errOperator'), conflicts: [] }
  return {
    text: t('webSetup.undoFailed', {
      message: error instanceof Error ? error.message : String(error),
    }),
    conflicts: [],
  }
}

function KeptWorkspaces({ proposal }: { proposal: SetupProposal }) {
  const kept = keptWorkspaces(proposal)
  if (kept.length === 0) return null
  return (
    <p className="text-small text-text-muted" data-testid="kept-workspaces">
      {t('webSetup.undoKept', { paths: kept.map((k) => k.path).join(', ') })}
    </p>
  )
}

/**
 * A setup request the gateway applied at once because the operator asked for it
 * themself: what changed, a restart if one is needed, and Undo. Once undone it
 * says so. The undo of an applied request (an agent undid it for the operator)
 * reads as "Undone" too. The agent's own summary stays labelled as the agent's.
 */
export function AppliedSetupCard({ proposal }: { proposal: SetupProposal }) {
  const rpc = useRpc()
  const { state: unlock } = useUnlock()
  const titleId = useId()
  const isUndo = (proposal.kind ?? 'proposal') === 'revert'
  const revert = useSetupProposals((s) =>
    proposal.revertedBy ? s.items[proposal.revertedBy] : undefined,
  )
  const undone = isUndo || !!proposal.revertedBy
  const [busy, setBusy] = useState(false)
  const [refusal, setRefusal] = useState<{ text: string; conflicts: string[] } | null>(null)
  const origin = autoApplied(proposal)?.origin ?? null
  const proved = unlock === 'proved'
  const entries = diffEntries(proposal.changes)
  const sessionKey = proposal.requester.sessionKey

  useEffect(() => {
    if (proposal.revertedBy) void ensureProposal(rpc, proposal.revertedBy)
  }, [rpc, proposal.revertedBy])

  const undo = async () => {
    setBusy(true)
    setRefusal(null)
    try {
      await undoProposal(rpc, proposal)
    } catch (error) {
      setRefusal(undoRefusal(error))
    } finally {
      setBusy(false)
    }
  }

  // Once undone, the restart that matters is the undo's, not the original change's.
  const restartNeeded =
    (undone && !isUndo ? revert?.result?.restartRequired : proposal.result?.restartRequired) ===
    true
  const state = undone ? 'undone' : 'applied'
  return (
    <article
      className="sp-card sp-applied"
      data-state={state}
      aria-labelledby={titleId}
      tabIndex={-1}
      data-unlock-place={proposal.id}
    >
      <header className="sp-head">
        <span className="sp-icon sp-icon-ok" aria-hidden>
          {undone ? <Undo2 /> : <CheckCircle2 />}
        </span>
        <div className="min-w-0 flex-1">
          <h3 id={titleId} className="sp-title">
            {undone ? t('webSetup.undoneTitle') : t('webSetup.appliedTitle')}
          </h3>
          <p className="sp-requester">
            <SubagentAvatar seed={proposal.requester.agentId} size={18} />
            <span>
              {isUndo
                ? t('webSetup.undoneByRequest', { id: proposal.revertOf ?? '' })
                : t('webSetup.appliedFrom', {
                    agent: proposal.requester.agentId,
                    where: whereLabel(origin),
                  })}
            </span>
          </p>
        </div>
        <Badge tone={undone ? 'neutral' : 'ok'} aria-hidden>
          {undone ? t('webSetup.undoneTitle') : t('webSetup.statusApplied')}
        </Badge>
      </header>

      <div className="sp-untrusted" role="group" aria-label={t('webSetup.untrustedLabel')}>
        <p className="sp-untrusted-label">{t('webSetup.untrustedLabel')}</p>
        <p className="sp-untrusted-text">{proposal.summary}</p>
      </div>

      <section aria-label={t('webSetup.appliedChanges')} className="sp-block">
        <h4 className="sp-h">{t('webSetup.appliedChanges')}</h4>
        {entries.length === 0 ? (
          <p className="text-small text-text-muted">{t('webSetup.noChanges')}</p>
        ) : (
          entries.map((entry) => <DiffView key={entry.path} entry={entry} pinOpen={false} />)
        )}
      </section>

      {restartNeeded ? <RestartBanner sessionKey={sessionKey} /> : null}

      {undone ? (
        <div className="sp-result" data-state="undone">
          <p className="sp-result-line">
            <RotateCcw aria-hidden className="size-4 text-text-muted" />
            <span>
              <strong>{t('webSetup.undoneTitle')}.</strong> {t('webSetup.undoneBody')}
            </span>
          </p>
          <KeptWorkspaces proposal={isUndo ? proposal : (revert ?? proposal)} />
        </div>
      ) : canUndo(proposal) ? (
        <div className="sp-actions">
          {!proved ? (
            <div className="sp-locked" role="note">
              <Lock aria-hidden className="size-4 shrink-0" />
              <p className="min-w-0 flex-1 text-small">{t('webSetup.undoLocked')}</p>
              <UnlockApprovalsButton />
            </div>
          ) : null}
          <div ref={answerRow} className="flex flex-wrap items-center gap-2">
            <Button
              variant="outline"
              disabled={!proved || busy}
              onClick={() => void undo()}
              title={t('webSetup.appliedUndoHint')}
            >
              <Undo2 aria-hidden />
              {busy ? t('webSetup.undoing') : t('webSetup.undo')}
            </Button>
            <span className="text-small text-text-muted">{t('webSetup.appliedUndoHint')}</span>
          </div>
          {refusal ? (
            <div role="alert" className="sp-error">
              <p>{refusal.text}</p>
              {refusal.conflicts.length > 0 ? (
                <ul role="list" className="sp-conflicts">
                  {refusal.conflicts.map((c) => (
                    <li key={c}>
                      <code>{c}</code>
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </article>
  )
}
