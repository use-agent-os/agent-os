import { useMemo } from 'react'
import { proposalsForSession } from '@/lib/setup-proposals'
import { useSetupProposals } from '@/lib/setup-proposals-store'
import { t } from '~/i18n'
import { SetupProposalCard } from './SetupProposalCard'

/** Setup requests an agent filed from this chat, above its composer (newest last). */
export function SetupProposalDock({ sessionKey }: { sessionKey: string }) {
  const items = useSetupProposals((s) => s.items)
  const supported = useSetupProposals((s) => s.supported)
  const mine = useMemo(
    () =>
      proposalsForSession(items, sessionKey)
        // The operator's own undo reads on the card it undid, not as a second card.
        .filter((p) => !(p.kind === 'revert' && items[p.revertOf ?? '']?.revertedBy === p.id))
        .slice(-3),
    [items, sessionKey],
  )
  if (!supported || mine.length === 0) return null
  return (
    <section className="sp-dock" aria-label={t('proposal.dock')}>
      {mine.map((p) => (
        <SetupProposalCard key={p.id} proposal={p} />
      ))}
    </section>
  )
}
