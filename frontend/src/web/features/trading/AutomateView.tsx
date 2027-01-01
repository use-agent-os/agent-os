import { useId, useState, type FormEvent, type ReactNode } from 'react'
import { t, type MessageKey } from '@/i18n'
import '@/i18n/en/webTrading'
import { chainName, errorText, sameAddress } from '@/views/trading/logic'
import { CHAINS, type Holding, type Token, type Wallet } from '@/views/trading/types'
import { Button } from '@/web/components/ui/button'
import { Card, CardHeader } from '@/web/components/ui/card'
import { Input } from '@/web/components/ui/input'
import { EVERY_CHOICES, positive } from './AutomationControls'
import { USD_STABLE } from './BridgeView'
import { clampSym } from './safety'
import { HoldingField, WalletField, holdingKey, usePayer, type Payer } from './ticket'
import { TokenField } from './TokenField'
import { isSignCancelled, useTradingWrite, type TradingWriteMethod } from './writes'

// Standing orders created on a paired browser: a recurring buy, a price
// trigger, a bracket. Created by the person they start at once (the engine
// asks for no second approval), so each is signed with the passkey after
// the sheet has listed its terms.

type Kind = 'dca' | 'trigger' | 'bracket'

const KINDS: readonly { value: Kind; key: MessageKey }[] = [
  { value: 'dca', key: 'webTrading.autoKindDca' },
  { value: 'trigger', key: 'webTrading.autoKindTrigger' },
  { value: 'bracket', key: 'webTrading.autoKindBracket' },
]

/** A price as the gateway takes it: dollars ("3800"), or a move from now ("-10%", "+15%"). */
export function parsePriceLine(text: string): string | null {
  const v = text.trim()
  if (!/^[+-]?\d+(\.\d+)?%?$/.test(v)) return null
  const n = Number(v.replace('%', ''))
  if (!Number.isFinite(n) || n === 0) return null
  // A bare price is never negative; only a percent carries a sign.
  if (!v.endsWith('%') && /^[+-]/.test(v)) return null
  return v
}

/** A percent of a position: above 0, at most 100. */
function share(text: string): number | null {
  const n = positive(text)
  return n !== null && n <= 100 ? n : null
}

export function Field({
  id,
  label,
  hint,
  children,
}: {
  id: string
  label: string
  hint?: string
  children: ReactNode
}) {
  return (
    <div className="flex flex-col gap-1">
      <label className="trd-note" htmlFor={id}>
        {label}
      </label>
      {children}
      {hint ? <p className="trd-note">{hint}</p> : null}
    </div>
  )
}

export function Text({
  id,
  value,
  onChange,
  bad,
  placeholder,
}: {
  id: string
  value: string
  onChange: (text: string) => void
  bad?: boolean
  placeholder?: string
}) {
  return (
    <Input
      id={id}
      inputMode="decimal"
      autoComplete="off"
      placeholder={placeholder}
      value={value}
      aria-invalid={bad || undefined}
      onChange={(e) => onChange(e.target.value)}
    />
  )
}

export function ChainField({
  id,
  value,
  onChange,
}: {
  id: string
  value: number
  onChange: (chainId: number) => void
}) {
  return (
    <Field id={id} label={t('webTrading.autoNetwork')}>
      <select
        id={id}
        className="field trd-select"
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
      >
        {CHAINS.map((c) => (
          <option key={c.id} value={c.id}>
            {chainName(c.id)}
          </option>
        ))}
      </select>
    </Field>
  )
}

/**
 * What a standing order pays with, or sells for: one of the paying wallet's
 * own holdings on the order's network (its coin, or a token the engine has
 * verified), never the token the order is about. It starts on the network's
 * USD stable when the wallet holds it, or on the network's coin when that
 * stable is the token itself, as the gateway would choose. The address shown
 * under it is the one the request names, so the signing sheet names it too;
 * "not chosen" sends none and leaves the choice to the gateway.
 */
function useQuote(payer: Payer, chainId: number | undefined, target: string | undefined) {
  // null: not touched, so the default stands; '': "not chosen", on purpose.
  const [key, setKey] = useState<string | null>(null)
  const choices = payer.holdings.filter(
    (h) =>
      h.chainId === chainId &&
      (h.token.native || h.token.verified) &&
      !(target && sameAddress(h.token.address, target)),
  )
  const stable = (h: Holding) =>
    !h.token.native && h.token.verified && h.token.symbol === USD_STABLE[h.chainId]
  const targetIsStable = payer.holdings.some(
    (h) => h.chainId === chainId && stable(h) && !!target && sameAddress(h.token.address, target),
  )
  const usual =
    choices.find(stable) ?? (targetIsStable ? choices.find((h) => h.token.native) : null) ?? null
  const chosen = key ? choices.find((h) => holdingKey(h) === key) : undefined
  const quote = key === '' ? null : (chosen ?? usual)
  return { quote, choices, pick: setKey }
}

function QuoteField({
  id,
  label,
  quote,
  choices,
  pick,
}: { id: string; label: string } & ReturnType<typeof useQuote>) {
  return (
    <Field id={id} label={label} hint={quote ? undefined : t('webTrading.autoQuoteUnnamed')}>
      <select
        id={id}
        className="field trd-select"
        value={quote ? holdingKey(quote) : ''}
        onChange={(e) => pick(e.target.value)}
      >
        <option value="">{t('webTrading.autoQuoteNone')}</option>
        {choices.map((h) => (
          <option key={holdingKey(h)} value={holdingKey(h)}>
            {clampSym(h.token.symbol)}
          </option>
        ))}
      </select>
      {quote ? (
        <p className="trd-note break-all font-mono" data-testid="trd-auto-quote">
          {quote.token.address}
        </p>
      ) : null}
    </Field>
  )
}

/** The `quote` a request carries: the address shown, or nothing at all. */
const named = (quote: Holding | null): { quote?: string } =>
  quote ? { quote: quote.token.address } : {}

/** Sends one create request and reports it; a closed sheet leaves the form as it was. */
function useCreate(onSubmitted: () => void) {
  const write = useTradingWrite()
  const [problem, setProblem] = useState<string | null>(null)
  const create = (method: TradingWriteMethod, params: Record<string, unknown>) => {
    setProblem(null)
    write.mutate(
      {
        method,
        params: { ...params, initiator: 'manual' },
        done: t('webTrading.autoCreated'),
        quiet: true,
      },
      {
        onSuccess: onSubmitted,
        onError: (err) => {
          if (!isSignCancelled(err)) setProblem(errorText(err))
        },
      },
    )
  }
  return { create, problem, pending: write.isPending }
}

interface FormProps {
  payer: Payer
  onSubmitted: () => void
}

function Footer({
  problem,
  pending,
  ready,
  label,
}: {
  problem: string | null
  pending: boolean
  ready: boolean
  label: string
}) {
  return (
    <>
      {problem ? (
        <p role="alert" className="text-small text-danger" data-testid="trd-auto-problem">
          {problem}
        </p>
      ) : null}
      <Button type="submit" variant="primary" disabled={!ready || pending}>
        {pending ? t('webTrading.swapSending') : label}
      </Button>
      <p className="trd-note">{t('webTrading.autoSignNote')}</p>
    </>
  )
}

function DcaForm({ payer, onSubmitted }: FormProps) {
  const id = useId()
  const [chainId, setChainId] = useState<number>(CHAINS[0]?.id ?? 8453)
  const [token, setToken] = useState<Token | null>(null)
  const [each, setEach] = useState('')
  const [every, setEvery] = useState(86400)
  const [cap, setCap] = useState('')
  const [runs, setRuns] = useState('')
  const [guard, setGuard] = useState('')
  const { create, problem, pending } = useCreate(onSubmitted)
  const picked = token && token.chainId === chainId ? token : null
  const pay = useQuote(payer, chainId, picked?.address)
  const eachUsd = positive(each)
  const capUsd = cap.trim() === '' ? undefined : positive(cap)
  const runsMax = runs.trim() === '' ? undefined : positive(runs)
  const maxPrice = guard.trim() === '' ? undefined : positive(guard)
  const runsOk = runsMax === undefined || (runsMax !== null && Number.isInteger(runsMax))
  const bounded = capUsd !== undefined || runsMax !== undefined
  const ready =
    !!picked && eachUsd !== null && capUsd !== null && runsOk && maxPrice !== null && bounded
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready || !picked) return
    create('trading.dca.create', {
      chainId,
      token: picked.address,
      ...named(pay.quote),
      usdPerRun: eachUsd,
      everySeconds: every,
      ...(capUsd ? { capUsd } : {}),
      ...(runsMax ? { runsMax } : {}),
      ...(maxPrice ? { maxPriceUsd: maxPrice } : {}),
      wallet: payer.from,
    })
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-4" data-testid="trd-auto-dca">
      <ChainField id={`${id}-chain`} value={chainId} onChange={setChainId} />
      <TokenField
        id={`${id}-token`}
        label={t('webTrading.swapBuy')}
        chainId={chainId}
        value={picked}
        onChange={setToken}
      />
      <QuoteField id={`${id}-quote`} label={t('webTrading.autoPayWith')} {...pay} />
      <Field id={`${id}-each`} label={t('webTrading.dcaEach')}>
        <Text id={`${id}-each`} value={each} onChange={setEach} placeholder="50" />
      </Field>
      <Field id={`${id}-every`} label={t('webTrading.dcaEvery')}>
        <select
          id={`${id}-every`}
          className="field trd-select"
          value={every}
          onChange={(e) => setEvery(Number(e.target.value))}
        >
          {EVERY_CHOICES.map((c) => (
            <option key={c.seconds} value={c.seconds}>
              {t(c.key)}
            </option>
          ))}
        </select>
      </Field>
      <Field id={`${id}-cap`} label={t('webTrading.dcaCap')} hint={t('webTrading.dcaBoundHint')}>
        <Text id={`${id}-cap`} value={cap} onChange={setCap} bad={capUsd === null} />
      </Field>
      <Field id={`${id}-runs`} label={t('webTrading.dcaRunsMax')}>
        <Text id={`${id}-runs`} value={runs} onChange={setRuns} bad={!runsOk} />
      </Field>
      <Field
        id={`${id}-guard`}
        label={t('webTrading.dcaGuard')}
        hint={t('webTrading.dcaGuardHint')}
      >
        <Text id={`${id}-guard`} value={guard} onChange={setGuard} bad={maxPrice === null} />
      </Field>
      <Footer
        problem={problem}
        pending={pending}
        ready={ready}
        label={
          ready && picked
            ? t('webTrading.dcaSubmit', { usd: each.trim(), symbol: clampSym(picked.symbol) })
            : t('webTrading.autoSubmitIdle')
        }
      />
    </form>
  )
}

type TriggerKind = 'sell' | 'buy' | 'alert'
type Direction = 'below' | 'above' | 'trail'

function TriggerForm({ payer, onSubmitted }: FormProps) {
  const id = useId()
  const [kind, setKind] = useState<TriggerKind>('sell')
  const [direction, setDirection] = useState<Direction>('below')
  const [heldKey, setHeldKey] = useState('')
  const [chainId, setChainId] = useState<number>(CHAINS[0]?.id ?? 8453)
  const [token, setToken] = useState<Token | null>(null)
  const [price, setPrice] = useState('')
  const [trail, setTrail] = useState('')
  const [size, setSize] = useState('100')
  const [spend, setSpend] = useState('')
  const { create, problem, pending } = useCreate(onSubmitted)

  const held = payer.holdings.find((h) => holdingKey(h) === heldKey) ?? null
  const picked = token && token.chainId === chainId ? token : null
  const target =
    kind === 'sell'
      ? held && { chainId: held.chainId, address: held.token.address, symbol: held.token.symbol }
      : picked && { chainId, address: picked.address, symbol: picked.symbol }
  const counter = useQuote(payer, target?.chainId, target?.address)
  // Only a sell can trail: a buy or an alert has no peak to fall from.
  const way: Direction = kind !== 'sell' && direction === 'trail' ? 'below' : direction
  const line = parsePriceLine(price)
  const trailPct = share(trail)
  const sizePct = share(size)
  const spendUsd = positive(spend)
  const whenOk = way === 'trail' ? trailPct !== null : line !== null
  const sizeOk = kind === 'sell' ? sizePct !== null : kind === 'buy' ? spendUsd !== null : true
  const ready = !!target && whenOk && sizeOk

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready || !target) return
    create('trading.trigger.create', {
      chainId: target.chainId,
      kind,
      token: target.address,
      // An alert trades nothing, so it names nothing to trade against.
      ...(kind === 'alert' ? {} : named(counter.quote)),
      direction: way,
      ...(way === 'trail' ? { trailPct } : { price: line }),
      ...(kind === 'sell' ? { amountPct: sizePct } : kind === 'buy' ? { amountUsd: spendUsd } : {}),
      wallet: payer.from,
    })
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-4" data-testid="trd-auto-trigger">
      <Field id={`${id}-kind`} label={t('webTrading.triggerDoes')}>
        <select
          id={`${id}-kind`}
          className="field trd-select"
          value={kind}
          onChange={(e) => setKind(e.target.value as TriggerKind)}
        >
          <option value="sell">{t('webTrading.triggerSell')}</option>
          <option value="buy">{t('webTrading.triggerBuy')}</option>
          <option value="alert">{t('webTrading.triggerAlert')}</option>
        </select>
      </Field>
      {kind === 'sell' ? (
        <HoldingField
          id={`${id}-held`}
          label={t('webTrading.autoPosition')}
          payer={payer}
          value={held}
          onChange={setHeldKey}
        />
      ) : (
        <>
          <ChainField id={`${id}-chain`} value={chainId} onChange={setChainId} />
          <TokenField
            id={`${id}-token`}
            label={t('webTrading.sendToken')}
            chainId={chainId}
            value={picked}
            onChange={setToken}
          />
        </>
      )}
      {kind === 'alert' ? null : (
        <QuoteField
          id={`${id}-quote`}
          label={t(kind === 'buy' ? 'webTrading.autoPayWith' : 'webTrading.autoSellFor')}
          {...counter}
        />
      )}
      <Field id={`${id}-dir`} label={t('webTrading.triggerWhen')}>
        <select
          id={`${id}-dir`}
          className="field trd-select"
          value={way}
          onChange={(e) => setDirection(e.target.value as Direction)}
        >
          <option value="below">{t('webTrading.triggerBelow')}</option>
          <option value="above">{t('webTrading.triggerAbove')}</option>
          {kind === 'sell' ? <option value="trail">{t('webTrading.triggerTrail')}</option> : null}
        </select>
      </Field>
      {way === 'trail' ? (
        <Field id={`${id}-trail`} label={t('webTrading.autoTrailPct')}>
          <Text
            id={`${id}-trail`}
            value={trail}
            onChange={setTrail}
            bad={trail !== '' && trailPct === null}
            placeholder="10"
          />
        </Field>
      ) : (
        <Field
          id={`${id}-price`}
          label={t('webTrading.autoPrice')}
          hint={t('webTrading.autoPriceHint')}
        >
          <Input
            id={`${id}-price`}
            autoComplete="off"
            placeholder="3800"
            value={price}
            aria-invalid={(price !== '' && line === null) || undefined}
            onChange={(e) => setPrice(e.target.value)}
          />
        </Field>
      )}
      {kind === 'sell' ? (
        <Field id={`${id}-size`} label={t('webTrading.autoSellPct')}>
          <Text id={`${id}-size`} value={size} onChange={setSize} bad={sizePct === null} />
        </Field>
      ) : kind === 'buy' ? (
        <Field id={`${id}-spend`} label={t('webTrading.autoSpendUsd')}>
          <Text id={`${id}-spend`} value={spend} onChange={setSpend} placeholder="50" />
        </Field>
      ) : null}
      <Footer
        problem={problem}
        pending={pending}
        ready={ready}
        label={
          ready && target
            ? t('webTrading.triggerSubmit', { symbol: clampSym(target.symbol) })
            : t('webTrading.autoSubmitIdle')
        }
      />
    </form>
  )
}

function BracketForm({ payer, onSubmitted }: FormProps) {
  const id = useId()
  const [heldKey, setHeldKey] = useState('')
  const [take, setTake] = useState('')
  const [stop, setStop] = useState('')
  const [trailing, setTrailing] = useState(false)
  const [trail, setTrail] = useState('')
  const [size, setSize] = useState('100')
  const { create, problem, pending } = useCreate(onSubmitted)
  const held = payer.holdings.find((h) => holdingKey(h) === heldKey) ?? null
  const counter = useQuote(payer, held?.chainId, held?.token.address)
  const takeLine = parsePriceLine(take)
  const stopLine = parsePriceLine(stop)
  const trailPct = share(trail)
  const sizePct = share(size)
  const ready =
    !!held &&
    takeLine !== null &&
    sizePct !== null &&
    (trailing ? trailPct !== null : stopLine !== null)
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready || !held) return
    create('trading.bracket.create', {
      chainId: held.chainId,
      token: held.token.address,
      ...named(counter.quote),
      takeProfit: takeLine,
      ...(trailing ? { trailPct } : { stopLoss: stopLine }),
      amountPct: sizePct,
      wallet: payer.from,
    })
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-4" data-testid="trd-auto-bracket">
      <HoldingField
        id={`${id}-held`}
        label={t('webTrading.autoPosition')}
        payer={payer}
        value={held}
        onChange={setHeldKey}
      />
      <QuoteField id={`${id}-quote`} label={t('webTrading.autoSellFor')} {...counter} />
      <Field
        id={`${id}-take`}
        label={t('webTrading.bracketTake')}
        hint={t('webTrading.autoPriceHint')}
      >
        <Input
          id={`${id}-take`}
          autoComplete="off"
          placeholder="+20%"
          value={take}
          aria-invalid={(take !== '' && takeLine === null) || undefined}
          onChange={(e) => setTake(e.target.value)}
        />
      </Field>
      <Field id={`${id}-stopkind`} label={t('webTrading.bracketStopKind')}>
        <select
          id={`${id}-stopkind`}
          className="field trd-select"
          value={trailing ? 'trail' : 'fixed'}
          onChange={(e) => setTrailing(e.target.value === 'trail')}
        >
          <option value="fixed">{t('webTrading.bracketStopFixed')}</option>
          <option value="trail">{t('webTrading.triggerTrail')}</option>
        </select>
      </Field>
      {trailing ? (
        <Field id={`${id}-trail`} label={t('webTrading.autoTrailPct')}>
          <Text
            id={`${id}-trail`}
            value={trail}
            onChange={setTrail}
            bad={trail !== '' && trailPct === null}
            placeholder="10"
          />
        </Field>
      ) : (
        <Field id={`${id}-stop`} label={t('webTrading.bracketStop')}>
          <Input
            id={`${id}-stop`}
            autoComplete="off"
            placeholder="-10%"
            value={stop}
            aria-invalid={(stop !== '' && stopLine === null) || undefined}
            onChange={(e) => setStop(e.target.value)}
          />
        </Field>
      )}
      <Field id={`${id}-size`} label={t('webTrading.autoSellPct')}>
        <Text id={`${id}-size`} value={size} onChange={setSize} bad={sizePct === null} />
      </Field>
      <Footer
        problem={problem}
        pending={pending}
        ready={ready}
        label={
          ready && held
            ? t('webTrading.bracketSubmit', { symbol: clampSym(held.token.symbol) })
            : t('webTrading.autoSubmitIdle')
        }
      />
    </form>
  )
}

export function AutomateView({
  wallets,
  wallet,
  onSubmitted,
}: {
  wallets: readonly Wallet[]
  wallet: string | undefined
  onSubmitted: () => void
}) {
  const payer = usePayer(wallets, wallet)
  const [kind, setKind] = useState<Kind>('dca')
  const id = useId()
  return (
    <Card
      padding="md"
      className="mx-auto flex w-full max-w-xl flex-col gap-4"
      data-testid="trd-auto"
    >
      <CardHeader title={t('webTrading.autoTitle')} />
      <Field id={`${id}-kind`} label={t('webTrading.autoKind')}>
        <select
          id={`${id}-kind`}
          className="field trd-select"
          value={kind}
          onChange={(e) => setKind(e.target.value as Kind)}
        >
          {KINDS.map((k) => (
            <option key={k.value} value={k.value}>
              {t(k.key)}
            </option>
          ))}
        </select>
      </Field>
      <WalletField id={`${id}-from`} payer={payer} onChange={() => undefined} />
      {kind === 'dca' ? (
        <DcaForm key={payer.from} payer={payer} onSubmitted={onSubmitted} />
      ) : kind === 'trigger' ? (
        <TriggerForm key={payer.from} payer={payer} onSubmitted={onSubmitted} />
      ) : (
        <BracketForm key={payer.from} payer={payer} onSubmitted={onSubmitted} />
      )}
    </Card>
  )
}
