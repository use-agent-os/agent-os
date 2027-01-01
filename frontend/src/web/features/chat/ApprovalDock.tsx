import { useMemo } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webChat'
import { useApprovals } from '@/services/approval-monitor'
import { useSteady } from '@/web/motion/Steady'
import { ApprovalCard, approvalTargetsSession } from '@/web/shell/ApprovalTray'

/**
 * Pending approvals for the open session: the upper part of the composer's panel.
 */
export function ApprovalDock({ sessionKey }: { sessionKey: string }) {
  const pending = useApprovals((s) => s.pending)
  const items = useMemo(
    () => pending.filter((a) => approvalTargetsSession(a, sessionKey)),
    [pending, sessionKey],
  )
  useSteady(items.length > 0)
  if (items.length === 0) return null
  const title = t('webChat.dockTitle', {
    tool: items[0]!.toolName || items[0]!.namespace || 'exec',
  })
  return (
    <section aria-label={title} className="anim-fade-in">
      <ul role="list">
        {items.map((item) => (
          <ApprovalCard key={item.id} item={item} />
        ))}
      </ul>
    </section>
  )
}
