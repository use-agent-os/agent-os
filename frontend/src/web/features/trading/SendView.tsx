import { Plus, X } from 'lucide-react'
import { useId, useState, type FormEvent } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import {
  errorText,
  formatAmount,
  fromRaw,
  isPositiveAmount,
  parseAmount,
  sameAddress,
  toRaw,
  walletLabel,
} from '@/views/trading/logic'
import type { Order, Wallet } from '@/views/trading/types'
import { Button } from '@/web/components/ui/button'
import { Card, CardHeader } from '@/web/components/ui/card'
import { Input } from '@/web/components/ui/input'
import { clampSym, clampText } from './safety'
import { HoldingField, WalletField, Warning, holdingKey, spendable, usePayer } from './ticket'
import { isSignCancelled, useTradingWrite } from './writes'

// A send typed on a paired browser: one token, from one wallet, to one or
// several addresses. Nothing prices it; the passkey's sheet shows every
// address whole before it is signed, and a send cannot be undone.

/** As many addresses as the signing sheet has words for (`sign-terms.ts`). */
export const SEND_MAX_RECIPIENTS = 20

const ADDRESS = /^0x[0-9a-fA-F]{40}$/
const ZERO = /^0x0{40}$/

const RECIPIENT_PROBLEMS = {
  notAddress: 'webTrading.sendBadAddress',
  zero: 'webTrading.sendZeroAddress',
  self: 'webTrading.sendSelf',
  repeated: 'webTrading.sendRepeated',
} as const

interface Line {
  key: number
  to: string
  amount: string
}

/** A typed address: one the chain can pay, and not the burn address. */
export function isRecipient(text: string): boolean {
  const to = text.trim()
  return ADDRESS.test(to) && !ZERO.test(to)
}

/** Why the form does not send to an address, each as the engine refuses it. */
export type RecipientProblem = 'notAddress' | 'zero' | 'self' | 'repeated'

/**
 * What stops one typed recipient, or null. The engine refuses each of these
 * (`trading/service.py`): stopping here spares a passkey tap on a request
 * that would fail. `earlier` are the addresses on the lines above it.
 */
export function recipientProblem(
  text: string,
  from: string | undefined,
  earlier: readonly string[],
): RecipientProblem | null {
  const to = text.trim()
  if (to === '') return null
  if (!ADDRESS.test(to)) return 'notAddress'
  if (ZERO.test(to)) return 'zero'
  if (from && sameAddress(to, from)) return 'self'
  if (earlier.some((other) => sameAddress(other, to))) return 'repeated'
  return null
}

export function SendView({
  wallets,
  wallet,
  onSubmitted,
}: {
  wallets: readonly Wallet[]
  wallet: string | undefined
  onSubmitted: () => void
}) {
  const payer = usePayer(wallets, wallet)
  const { from, holdings } = payer
  const [tokenKey, setTokenKey] = useState('')
  const token = holdings.find((h) => holdingKey(h) === tokenKey) ?? null
  const [lines, setLines] = useState<Line[]>([{ key: 0, to: '', amount: '' }])
  const [nextKey, setNextKey] = useState(1)
  const [problem, setProblem] = useState<string | null>(null)
  const write = useTradingWrite()
  const id = useId()

  const edit = (key: number, change: Partial<Line>) => {
    setLines((rows) => rows.map((row) => (row.key === key ? { ...row, ...change } : row)))
    setProblem(null)
  }
  const decimals = token?.token.decimals ?? 18
  const parsed = lines.map((row) => ({
    ...row,
    to: row.to.trim(),
    value: parseAmount(row.amount),
  }))
  const total = parsed.reduce((sum, row) => sum + (row.value ? toRaw(row.value, decimals) : 0n), 0n)
  const over = !!token && total > toRaw(token.amount, decimals)
  const problems = parsed.map((row, i) =>
    recipientProblem(
      row.to,
      from,
      parsed.slice(0, i).map((r) => r.to),
    ),
  )
  const complete =
    !!token &&
    parsed.every((row, i) => isRecipient(row.to) && !problems[i] && isPositiveAmount(row.value)) &&
    !over
  const ready = complete && !write.isPending

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready || !token) return
    setProblem(null)
    write.mutate(
      {
        method: 'trading.send',
        params: {
          chainId: token.chainId,
          wallet: from,
          token: token.token.address,
          recipients: parsed.map((row) => ({ to: row.to, amount: row.value })),
          initiator: 'manual',
        },
        done: t('webTrading.sendSent'),
        quiet: true,
      },
      {
        onSuccess: (result) => {
          const orders = (result as { orders?: Order[] } | null)?.orders ?? []
          setLines([{ key: nextKey, to: '', amount: '' }])
          setNextKey((n) => n + 1)
          if (orders.length > 0) onSubmitted()
        },
        onError: (err) => {
          if (!isSignCancelled(err)) setProblem(errorText(err))
        },
      },
    )
  }

  const symbol = token ? clampSym(token.token.symbol) : ''
  return (
    <Card asChild padding="md" className="mx-auto w-full max-w-xl">
      <form onSubmit={submit} className="flex flex-col gap-4" data-testid="trd-send">
        <CardHeader title={t('webTrading.sendTitle')} />
        <WalletField id={`${id}-from`} payer={payer} onChange={() => setTokenKey('')} />
        <HoldingField
          id={`${id}-token`}
          label={t('webTrading.sendToken')}
          payer={payer}
          value={token}
          onChange={(key) => {
            setTokenKey(key)
            setProblem(null)
          }}
        />
        {token ? (
          <>
            <p className="trd-note">
              {t('webTrading.swapBalance')} {formatAmount(token.amount)} {symbol}
            </p>
            <ul className="flex flex-col gap-3" aria-label={t('webTrading.sendRecipients')}>
              {parsed.map((row, i) => {
                const own = wallets.find((w) => sameAddress(w.address, row.to))
                const stop = problems[i] ?? null
                const bad = stop !== null
                // The token's address where a person's goes: sent if signed,
                // so it is said here and again, in capitals, on the sheet.
                const contract = !token.token.native && sameAddress(row.to, token.token.address)
                return (
                  <li key={row.key} className="flex flex-col gap-1" data-testid="trd-send-line">
                    <div className="flex items-end gap-2">
                      <label className="flex min-w-0 flex-1 flex-col gap-1">
                        <span className="trd-note">{t('webTrading.sendTo', { index: i + 1 })}</span>
                        <Input
                          className="trd-mono"
                          autoComplete="off"
                          autoCapitalize="off"
                          spellCheck={false}
                          placeholder="0x…"
                          value={lines[i]?.to ?? ''}
                          aria-invalid={bad || undefined}
                          onChange={(e) => edit(row.key, { to: e.target.value })}
                        />
                      </label>
                      <label className="flex w-32 flex-col gap-1">
                        <span className="trd-note">
                          {t('webTrading.sendAmount', { index: i + 1 })}
                        </span>
                        <Input
                          inputMode="decimal"
                          autoComplete="off"
                          placeholder="0"
                          value={lines[i]?.amount ?? ''}
                          onChange={(e) => edit(row.key, { amount: e.target.value })}
                        />
                      </label>
                      {lines.length > 1 ? (
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon-sm"
                          aria-label={t('webTrading.sendRemove', { index: i + 1 })}
                          onClick={() => setLines((rows) => rows.filter((r) => r.key !== row.key))}
                        >
                          <X aria-hidden />
                        </Button>
                      ) : null}
                    </div>
                    {stop ? (
                      <p role="alert" className="text-small text-danger">
                        {t(RECIPIENT_PROBLEMS[stop])}
                      </p>
                    ) : contract ? (
                      <Warning>{t('webTrading.sendTokenContract', { symbol })}</Warning>
                    ) : own ? (
                      <p className="trd-note">
                        {t('webTrading.sendOwnWallet', { label: clampText(walletLabel(own), 32) })}
                      </p>
                    ) : null}
                  </li>
                )
              })}
            </ul>
            <div className="flex flex-wrap gap-2">
              {lines.length === 1 ? (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => edit(lines[0]?.key ?? 0, { amount: spendable(token) })}
                >
                  {t('webTrading.swapMax')}
                </Button>
              ) : null}
              {lines.length < SEND_MAX_RECIPIENTS ? (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    setLines((rows) => [...rows, { key: nextKey, to: '', amount: '' }])
                    setNextKey((n) => n + 1)
                  }}
                >
                  <Plus aria-hidden />
                  {t('webTrading.sendAdd')}
                </Button>
              ) : null}
            </div>
            {lines.length > 1 && total > 0n ? (
              <p className="trd-note" data-testid="trd-send-total">
                {t('webTrading.sendTotal', {
                  amount: formatAmount(fromRaw(total, decimals)),
                  symbol,
                  count: lines.length,
                })}
              </p>
            ) : null}
            {over ? (
              <p role="alert" className="text-small text-danger">
                {t('webTrading.swapOverBalance')}
              </p>
            ) : null}
            {token.token.native ? null : <p className="trd-note">{t('webTrading.sendGasNote')}</p>}
          </>
        ) : null}

        {problem ? (
          <p role="alert" className="text-small text-danger" data-testid="trd-send-problem">
            {problem}
          </p>
        ) : null}
        <Button type="submit" variant="primary" disabled={!ready}>
          {write.isPending
            ? t('webTrading.swapSending')
            : complete
              ? t('webTrading.sendSubmit', {
                  amount: formatAmount(fromRaw(total, decimals)),
                  symbol,
                })
              : t('webTrading.sendSubmitIdle')}
        </Button>
        <p className="trd-note">{t('webTrading.sendSignNote')}</p>
      </form>
    </Card>
  )
}
