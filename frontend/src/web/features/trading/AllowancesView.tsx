import { useQuery } from '@tanstack/react-query'
import { ShieldCheck } from 'lucide-react'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import { useConnection } from '@/stores/connection'
import { errorText, formatAmount, shortAddress } from '@/views/trading/logic'
import type { Allowance, AllowanceList } from '@/views/trading/types'
import { Button } from '@/web/components/ui/button'
import { Card } from '@/web/components/ui/card'
import { EmptyState, ErrorState } from '@/web/components/ui/states'
import { TRADING_ROOT } from './data'
import { Amount, ExplorerLink, Money, TokenCell } from './parts'
import { addressUrl, clampText } from './safety'
import { ask, useTradingWrite } from './writes'

// What the shown wallets let other contracts spend, and the one thing to do
// about it: revoke. Paired browsers only; the list makes the engine read the
// chain, so it is asked through `ask()`. A spender's name and link in the
// payload come from third parties: the name is clamped text, and the link is
// built here from the address.

function useAllowances(wallet: string | undefined) {
  const rpc = useRpc()
  const connected = useConnection((s) => s.state === 'connected')
  return useQuery<AllowanceList>({
    // Under the page's prefix: a finished revoke refetches it.
    queryKey: [TRADING_ROOT, 'allowances', wallet ?? 'all'],
    enabled: connected,
    queryFn: () => ask(rpc, 'trading.allowances.list', wallet ? { wallet } : {}),
    refetchInterval: (q) => (q.state.data?.scanning ? 3_000 : 60_000),
  })
}

const rowKey = (a: Allowance): string =>
  `${a.chainId}:${a.wallet}:${a.token.address}:${a.spender}`.toLowerCase()

function Row({ a }: { a: Allowance }) {
  const write = useTradingWrite()
  const label = a.spenderLabel ? clampText(a.spenderLabel, 28) : null
  return (
    <tr data-testid="trd-allowance">
      <td data-col="asset">
        <TokenCell
          symbol={a.token.symbol}
          name={a.token.name}
          address={a.token.address}
          chainId={a.chainId}
          verified={a.token.verified}
        />
      </td>
      <td data-col="spender">
        <ExplorerLink
          href={addressUrl(a.chainId, a.spender)}
          label={t('webTrading.allowanceSpenderLink')}
        >
          <span>
            {label ? <span>{label} </span> : null}
            <span className="trd-mono trd-note">{shortAddress(a.spender)}</span>
          </span>
        </ExplorerLink>
      </td>
      <td data-col="amount" className="trd-cell-num">
        {a.readFailed || a.allowance === null ? (
          <span className="trd-note">{t('webTrading.allowanceUnread')}</span>
        ) : a.unlimited ? (
          <span className="trd-num" data-tone="down">
            {t('webTrading.allowanceUnlimited')}
          </span>
        ) : (
          <Amount text={formatAmount(a.allowance)} />
        )}
      </td>
      <td data-col="value" className="trd-cell-num">
        <Money value={a.exposureUsd} />
      </td>
      <td data-col="action" className="trd-cell-action">
        <Button
          variant="outline"
          size="sm"
          disabled={write.isPending}
          onClick={() =>
            write.mutate({
              method: 'trading.allowances.revoke',
              params: {
                chainId: a.chainId,
                wallet: a.wallet,
                token: a.token.address,
                spender: a.spender,
                initiator: 'manual',
              },
              done: t('webTrading.allowanceRevoked'),
            })
          }
        >
          {t('webTrading.allowanceRevoke')}
        </Button>
      </td>
    </tr>
  )
}

export function AllowancesView({ wallet }: { wallet: string | undefined }) {
  const list = useAllowances(wallet)
  if (list.isPending) return <p className="trd-note">{t('webTrading.allowanceReading')}</p>
  if (list.isError && !list.data)
    return (
      <ErrorState
        title={t('webTrading.errorTitle')}
        message={errorText(list.error)}
        onRetry={() => void list.refetch()}
      />
    )
  const rows = list.data?.allowances ?? []
  const scanning = list.data?.scanning === true
  return (
    <div className="flex flex-col gap-4" data-testid="trd-allowances">
      {scanning ? (
        <p className="trd-note" role="status">
          {t('webTrading.allowanceScanning')}
        </p>
      ) : null}
      {rows.length === 0 ? (
        <EmptyState
          icon={<ShieldCheck />}
          title={t('webTrading.allowanceEmpty')}
          description={t('webTrading.allowanceEmptyBody')}
        />
      ) : (
        <Card padding="none" className="trd-table-wrap">
          <table className="trd-table" aria-label={t('webTrading.viewAllowances')}>
            <thead>
              <tr>
                <th scope="col" data-col="asset">
                  {t('webTrading.colAsset')}
                </th>
                <th scope="col" data-col="spender">
                  {t('webTrading.colSpender')}
                </th>
                <th scope="col" data-col="amount" className="trd-cell-num">
                  {t('webTrading.colAllowance')}
                </th>
                <th scope="col" data-col="value" className="trd-cell-num">
                  {t('webTrading.colExposure')}
                </th>
                <th scope="col" data-col="action">
                  <span className="sr-only">{t('webTrading.allowanceRevoke')}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((a) => (
                <Row key={rowKey(a)} a={a} />
              ))}
            </tbody>
          </table>
        </Card>
      )}
      <p className="trd-note">{t('webTrading.allowanceNote')}</p>
    </div>
  )
}
