import { Eye, EyeOff, Lock, Power, Info, Unplug, Vault, Wallet as WalletIcon } from 'lucide-react'
import { useId, useState, type ReactNode } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import { activeFirst, errorText, sameAddress, syncShown, walletLabel } from '@/views/trading/logic'
import { Button } from '@/web/components/ui/button'
import { Card, CardHeader } from '@/web/components/ui/card'
import { PageHeader } from '@/web/components/ui/page-header'
import { SegmentedControl } from '@/web/components/ui/segmented-control'
import { EmptyState, ErrorState, LoadingRegion, Skeleton } from '@/web/components/ui/states'
import { PAGE_CLASS } from '@/web/features/home/overview-ui'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import '@/web/styles/page-trading.css'
import {
  useChainReadProblems,
  usePortfolio,
  useTradingInvalidation,
  useTradingStatus,
  useVaultStatus,
  useWallets,
} from './data'
import { AllowancesView } from './AllowancesView'
import { AutomationsView } from './AutomationsView'
import { HoldingsView } from './HoldingsView'
import { HistoryView } from './HistoryView'
import { LiquidityView } from './LiquidityView'
import { MarketsView } from './MarketsView'
import { OrdersView } from './OrdersView'
import { OverviewView } from './OverviewView'
import { clampText, useBalancePrivacy } from './safety'
import { TradeView } from './TradeView'
import { LockButton, UnlockForm } from './VaultAccess'
import {
  AddWallets,
  BatchKeys,
  VaultSetupForm,
  WalletsView,
  type Batch,
  type BulkSaid,
} from './WalletsView'
import { useCanWrite } from './writes'

// The Trading page: the engine's wallets, holdings, orders, automations,
// history, markets and liquidity positions. It walks the same gates the desktop desk does
// (engine on, vault created, vault unlocked, a wallet exists) and says at
// each one why nothing shows and where to change that. For most connections
// it is read-only and never offers the change itself. A paired browser
// (`useCanWrite`) can also unlock and lock the vault, and approve or reject
// what waits for the owner, each held to its passkey by the gateway. Every
// read goes through `data.ts`, every write through `writes.ts`.

export type TradingView =
  | 'overview'
  | 'holdings'
  | 'swap'
  | 'orders'
  | 'automations'
  | 'history'
  | 'markets'
  | 'liquidity'
  | 'allowances'
  | 'wallets'

const VIEWS: readonly { value: TradingView; key: Parameters<typeof t>[0] }[] = [
  { value: 'overview', key: 'webTrading.viewOverview' },
  { value: 'holdings', key: 'webTrading.viewHoldings' },
  { value: 'swap', key: 'webTrading.viewTrade' },
  { value: 'orders', key: 'webTrading.viewOrders' },
  { value: 'automations', key: 'webTrading.automations' },
  { value: 'history', key: 'webTrading.viewHistory' },
  { value: 'markets', key: 'webTrading.viewMarkets' },
  { value: 'liquidity', key: 'webTrading.viewLiquidity' },
  { value: 'allowances', key: 'webTrading.viewAllowances' },
  { value: 'wallets', key: 'webTrading.viewWallets' },
]

/** Views that exist on a paired browser only. */
const PAIRED_VIEWS: ReadonlySet<TradingView> = new Set(['swap', 'allowances', 'wallets'])

function PrivacyToggle() {
  const hidden = useBalancePrivacy((s) => s.hidden)
  const toggle = useBalancePrivacy((s) => s.toggle)
  return (
    <Button variant="outline" size="sm" aria-pressed={hidden} onClick={toggle}>
      {hidden ? <Eye aria-hidden /> : <EyeOff aria-hidden />}
      {hidden ? t('webTrading.showAmounts') : t('webTrading.hideAmounts')}
    </Button>
  )
}

function Gate({
  icon,
  title,
  body,
  action,
}: {
  icon: ReactNode
  title: string
  body: string
  action?: ReactNode
}) {
  return <EmptyState icon={icon} title={title} description={body} action={action} />
}

/**
 * While the gateway is unreachable the page keeps its last figures; this says
 * they may be stale. It follows the shell's status dot (the same grace
 * period, so a blip says nothing) and goes once the connection is back and
 * the reads refetch. A status: announced once when it appears.
 */
function OfflineNotice() {
  const connected = useDisplayedConnection() === 'connected'
  if (connected) return null
  return (
    <p className="trd-callout trd-offline" role="status">
      <Unplug aria-hidden className="size-4 shrink-0" />
      {t('webTrading.offline')}
    </p>
  )
}

function PageLoading() {
  return (
    <LoadingRegion label={t('webTrading.loading')} className="flex flex-col gap-5">
      <div className="trd-figures">
        {[0, 1, 2, 3].map((i) => (
          <Skeleton key={i} className="h-24 rounded-card" />
        ))}
      </div>
      <Skeleton className="h-64 rounded-card" />
    </LoadingRegion>
  )
}

export function TradingPage() {
  useTradingInvalidation()
  const status = useTradingStatus()
  const enabled = status.data?.enabled === true
  const vault = useVaultStatus(enabled)
  const open = enabled && vault.data?.initialized === true && vault.data.unlocked
  const wallets = useWallets(open)
  const [picked, setWallet] = useState<string>('')
  // A wallet removed elsewhere falls back to all wallets, as the picker shows.
  const wallet = wallets.wallets.some((w) => sameAddress(w.address, picked)) ? picked : ''
  const [chosen, setView] = useState<TradingView | null>(null)
  // What a bulk create or import answers stands until the owner closes it. A
  // batch whose keys can still be shown is the whole page, above every state
  // below. Words wait in the forms of Wallets until the next try; the first
  // wallets open that view for them, and no view that was chosen is left.
  const [batches, setBatches] = useState<readonly Batch[]>([])
  const [said, setSaid] = useState<BulkSaid | null>(null)
  const view = chosen ?? (said ? 'wallets' : 'overview')
  const bulk = {
    said,
    onSaid: setSaid,
    onBatch: (batch: Batch) => setBatches((prev) => [...prev, batch]),
  }
  // The first wallets, sent for in bulk: on the list or not, their forms wait for the answer.
  const [sendingFirst, setSendingFirst] = useState(0)
  const ready = open && wallets.wallets.length > 0
  const portfolio = usePortfolio(wallet || undefined, ready)
  const atTotals = view === 'overview' || view === 'holdings'
  const problems = useChainReadProblems(wallet || undefined, ready && atTotals)
  // As the desktop desk: the portfolio's or the engine's waited-on pass.
  const syncing = syncShown(portfolio.data) || syncShown(status.data)
  const pickerId = useId()
  const canWrite = useCanWrite()

  const statusFailed = status.isError && !status.data
  let body: ReactNode
  // A locked vault has forgotten the batch, and no key stays on screen over it.
  if (batches[0] && vault.data?.unlocked !== false)
    body = (
      <Card padding="md" className="flex flex-col gap-3">
        <CardHeader title={t('webTrading.walletCreateTitle')} />
        <BatchKeys
          key={batches[0].batchId}
          batch={batches[0]}
          onDone={() => setBatches((prev) => prev.slice(1))}
        />
      </Card>
    )
  else if (status.isPending || (enabled && vault.isPending)) body = <PageLoading />
  // A refresh that fails leaves the last answer, and the page, standing.
  else if (statusFailed || (vault.isError && !vault.data))
    body = (
      <ErrorState
        title={t('webTrading.errorTitle')}
        message={errorText(statusFailed ? status.error : vault.error)}
        onRetry={() => void (statusFailed ? status.refetch() : vault.refetch())}
      />
    )
  else if (!enabled)
    body = (
      <Gate
        icon={<Power />}
        title={t('webTrading.disabledTitle')}
        body={t('webTrading.disabledBody')}
      />
    )
  else if (!vault.data?.initialized)
    body = (
      <Gate
        icon={<Vault />}
        title={t('webTrading.noVaultTitle')}
        body={t(canWrite ? 'webTrading.noVaultBodyPaired' : 'webTrading.noVaultBody')}
        action={canWrite ? <VaultSetupForm /> : undefined}
      />
    )
  else if (!vault.data.unlocked)
    body = (
      <Gate
        icon={<Lock />}
        title={t('webTrading.lockedTitle')}
        body={t(canWrite ? 'webTrading.lockedBodyPaired' : 'webTrading.lockedBody')}
        action={canWrite ? <UnlockForm /> : undefined}
      />
    )
  else if (wallets.isPending) body = <PageLoading />
  else if (wallets.isError && !wallets.data)
    body = (
      <ErrorState
        title={t('webTrading.errorTitle')}
        message={errorText(wallets.error)}
        onRetry={() => void wallets.refetch()}
      />
    )
  else if (wallets.wallets.length === 0 || sendingFirst > 0)
    body = (
      <Gate
        icon={<WalletIcon />}
        title={t('webTrading.noWalletsTitle')}
        body={t(canWrite ? 'webTrading.noWalletsBodyPaired' : 'webTrading.noWalletsBody')}
        action={
          canWrite ? (
            <AddWallets
              {...bulk}
              onSaid={(next) => {
                // Whatever was chosen before the last wallet went: the words are read first.
                if (next) setView(null)
                setSaid(next)
              }}
              onSending={(n) => setSendingFirst((prev) => prev + n)}
            />
          ) : undefined
        }
      />
    )
  else
    body = (
      <>
        <div className="trd-toolbar">
          <SegmentedControl
            aria-label={t('webTrading.views')}
            value={view}
            onChange={setView}
            // The tickets and the allowances show on a paired browser only.
            options={VIEWS.filter((v) => canWrite || !PAIRED_VIEWS.has(v.value)).map((v) => ({
              value: v.value,
              label: t(v.key),
            }))}
            className="trd-views"
          />
          <label className="trd-picker" htmlFor={pickerId}>
            <span className="sr-only">{t('webTrading.walletPicker')}</span>
            <select
              id={pickerId}
              className="field trd-select"
              value={wallet}
              onChange={(e) => setWallet(e.target.value)}
            >
              <option value="">{t('webTrading.allWallets')}</option>
              {activeFirst(wallets.wallets).map((w) => (
                <option key={w.address} value={w.address}>
                  {clampText(walletLabel(w), 32)}
                  {w.primary ? ` · ${t('webTrading.primary')}` : ''}
                </option>
              ))}
            </select>
          </label>
        </div>
        {view === 'swap' && canWrite ? (
          <TradeView
            wallets={wallets.wallets}
            wallet={wallet || undefined}
            onSubmitted={() => setView('orders')}
            onAutomated={() => setView('automations')}
          />
        ) : view === 'allowances' && canWrite ? (
          <AllowancesView wallet={wallet || undefined} />
        ) : view === 'wallets' && canWrite ? (
          <WalletsView
            wallets={wallets.wallets}
            vault={vault.data}
            bulk={{
              ...bulk,
              onSaid: (next) => {
                // A new try from here: the view stays, without the words that opened it.
                if (!next) setView('wallets')
                setSaid(next)
              },
            }}
          />
        ) : view === 'orders' ? (
          <OrdersView wallet={wallet || undefined} />
        ) : view === 'automations' ? (
          <AutomationsView wallets={wallets.wallets} wallet={wallet || undefined} />
        ) : view === 'history' ? (
          <HistoryView
            wallet={wallet || undefined}
            chains={(status.data?.chains ?? []).map((c) => c.chainId)}
            portfolio={portfolio.data}
          />
        ) : view === 'liquidity' ? (
          <LiquidityView
            wallets={wallets.wallets}
            wallet={wallet || undefined}
            onSubmitted={() => setView('orders')}
          />
        ) : view === 'markets' ? (
          <MarketsView chains={(status.data?.chains ?? []).map((c) => c.chainId)} />
        ) : portfolio.isError && !portfolio.data ? (
          <ErrorState
            title={t('webTrading.errorTitle')}
            message={errorText(portfolio.error)}
            onRetry={() => void portfolio.refetch()}
          />
        ) : !portfolio.data ? (
          <PageLoading />
        ) : view === 'overview' ? (
          <OverviewView portfolio={portfolio.data} syncing={syncing} problems={problems} />
        ) : view === 'holdings' ? (
          <HoldingsView
            portfolio={portfolio.data}
            syncing={syncing}
            problems={problems}
            wallet={wallet || undefined}
          />
        ) : (
          // A paired browser's view on a connection that stopped being one.
          <OverviewView portfolio={portfolio.data} syncing={syncing} problems={problems} />
        )}
      </>
    )

  return (
    <div className={PAGE_CLASS} data-testid="trading-page">
      <PageHeader
        title={t('webTrading.title')}
        description={t('webTrading.subtitle')}
        actions={
          ready || (open && canWrite) ? (
            <>
              {open && canWrite ? <LockButton /> : null}
              {ready ? <PrivacyToggle /> : null}
            </>
          ) : null
        }
        footer={
          <p className="trd-readonly">
            <Info aria-hidden className="size-3.5 shrink-0" />
            {t(canWrite ? 'webTrading.pairedNote' : 'webTrading.readOnlyNote')}
          </p>
        }
      />
      <OfflineNotice />
      {body}
    </div>
  )
}
