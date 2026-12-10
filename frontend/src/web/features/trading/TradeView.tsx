import { useState } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import type { Wallet } from '@/views/trading/types'
import { SegmentedControl } from '@/web/components/ui/segmented-control'
import { AutomateView } from './AutomateView'
import { BridgeView } from './BridgeView'
import { SendView } from './SendView'
import { SwapView } from './SwapView'

// The tickets of a paired browser: what it can type and send itself.

type Ticket = 'swap' | 'send' | 'bridge' | 'automate'

const TICKETS: readonly { value: Ticket; key: Parameters<typeof t>[0] }[] = [
  { value: 'swap', key: 'webTrading.ticketSwap' },
  { value: 'send', key: 'webTrading.ticketSend' },
  { value: 'bridge', key: 'webTrading.ticketBridge' },
  { value: 'automate', key: 'webTrading.ticketAutomate' },
]

export function TradeView({
  onAutomated,
  ...props
}: {
  wallets: readonly Wallet[]
  /** The page's wallet filter; empty when it shows every wallet. */
  wallet: string | undefined
  /** The engine took an order: the page moves to its orders. */
  onSubmitted: () => void
  /** A standing order was set up: the page moves to its automations. */
  onAutomated: () => void
}) {
  const [ticket, setTicket] = useState<Ticket>('swap')
  return (
    <div className="flex flex-col items-center gap-4">
      <SegmentedControl
        aria-label={t('webTrading.tickets')}
        value={ticket}
        onChange={setTicket}
        options={TICKETS.map((v) => ({ value: v.value, label: t(v.key) }))}
      />
      {ticket === 'send' ? (
        <SendView {...props} />
      ) : ticket === 'bridge' ? (
        <BridgeView {...props} />
      ) : ticket === 'automate' ? (
        <AutomateView {...props} onSubmitted={onAutomated} />
      ) : (
        <SwapView {...props} />
      )}
    </div>
  )
}
