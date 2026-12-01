import { useEffect } from 'react'
import { useRpc } from '@/app/providers'
import { useSetupProposals } from '@/lib/setup-proposals-store'
import { ensureProposal } from '@/lib/setup-sync'
import { AppliedSetupCard, isAppliedCard } from './AppliedSetupCard'
import { SetupProposalCard } from './SetupProposalCard'

/**
 * The card for the proposal a `propose_setup` tool call filed, inline in the
 * transcript where the agent asked: the approval card while it waits, the
 * "Applied" card (with Undo) when the gateway applied it at once. The proposal itself lives on the gateway
 * and is read by id; on a gateway that has no setup methods (or a connection
 * that may not read them) nothing renders and the tool row stays as it was.
 */
export function SetupToolCard({ proposalId }: { proposalId: string }) {
  const rpc = useRpc()
  const proposal = useSetupProposals((s) => s.items[proposalId])
  const supported = useSetupProposals((s) => s.supported)
  useEffect(() => {
    if (!proposal && supported) void ensureProposal(rpc, proposalId)
  }, [rpc, proposal, supported, proposalId])
  if (!proposal) return null
  return (
    <div className="sp-inline" data-setup-card>
      {isAppliedCard(proposal) ? (
        <AppliedSetupCard proposal={proposal} />
      ) : (
        <SetupProposalCard proposal={proposal} context="chat" />
      )}
    </div>
  )
}
