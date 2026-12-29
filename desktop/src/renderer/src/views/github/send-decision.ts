import { useCallback } from 'react'
import { useRpc } from '@/app/providers'
import type { Confirm } from '@/lib/github/use-send-decision'
import { t } from '~/i18n'
import { isTouchIdDeclined, requireBiometric } from '~/lib/biometric-gate'
import { signRequestParams, signsRequest } from '~/lib/signed-request'
import { fill } from '~/views/files/text'

/** What a prompt of this Mac for the ticket's change is known by (`useTouchIdPrompt`). */
export const promptOf = (ticketId: string) => `ticket:${ticketId}`

/**
 * What stands before an approval on this Mac. A gateway that knows it by its key wants
 * the approval signed: main puts every term into words itself, asks in a dialog of its own
 * and by Touch ID, and signs. For any other gateway Touch ID is asked for where Settings ›
 * Security says so; publishing cannot be undone, so it counts as high-risk.
 *
 * Whatever goes wrong in here, nothing was sent, and that is what it says.
 */
export function useConfirmApproval(): Confirm {
  const rpc = useRpc()
  return useCallback<Confirm>(
    async (method, terms, wanted) => {
      const ticket = String(terms.ticketId)
      try {
        if (!signsRequest(method)) {
          const reason = fill(t('github.approve.reason'), {
            attempt: String(terms.attempt),
            ticket,
          })
          await requireBiometric('approve-high', reason, promptOf(ticket))
          return terms
        }
        // Main asks once the gateway gave a number to sign. That can take a while, and
        // nobody is asked about a question that was closed meanwhile.
        const call = async (name: string, params: Record<string, unknown>) => {
          const answer = await rpc.call(name, params)
          if (!wanted()) throw new Error(t('github.approve.declined'))
          return answer
        }
        return await signRequestParams(call, method, terms)
      } catch (error) {
        if (isTouchIdDeclined(error)) throw new Error(t('github.approve.declined'))
        const message = error instanceof Error ? error.message : String(error)
        throw new Error(fill(t('github.approve.notSent'), { message }))
      }
    },
    [rpc],
  )
}
