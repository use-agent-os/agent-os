import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { toast } from 'sonner'
import { useStood } from '@/lib/use-stood'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webTrading'
import { errorText, sameAddress } from '@/views/trading/logic'
import type { Wallet, WalletStatus } from '@/views/trading/types'
import { Badge } from '@/web/components/ui/badge'
import { Button } from '@/web/components/ui/button'
import { Card, CardHeader } from '@/web/components/ui/card'
import { Input, fieldVariants } from '@/web/components/ui/input'
import { clampText } from './safety'
import { Warning } from './ticket'
import { isSignCancelled, useVaultWrite, type TradingWriteMethod } from './writes'

// Wallets and the vault, from a paired browser: create, import, rename,
// choose the primary, export, remove, and the vault's password and unlock
// mode. Every one is signed with the passkey. A password or key typed here
// is sent beside the signature, never inside it, and is dropped from this
// page's state the moment it is sent; a key that comes back is held only
// while it is on screen.

/** The gateway's own limits (`trading/service.py`). */
export const WALLET_BATCH_MAX = 30
export const WALLET_IMPORT_MAX = 100
/**
 * The gateway removes up to 100 at once; the signing sheet names every
 * wallet it removes by its whole address, and has room for this many. More
 * are removed in more than one go, each one read and signed.
 */
export const WALLET_REMOVE_MAX = 20
/** A key on screen is taken off it after this long, and when the page is left. */
export const WALLET_SECRET_SHOWN_MS = 120_000
/** The vault refuses a shorter password. */
export const VAULT_PASSWORD_MIN = 8

/** Sends one vault write; a closed signing sheet is silent, a refusal is kept to show. */
function useAct() {
  const vault = useVaultWrite()
  const [problem, setProblem] = useState<string | null>(null)
  const act = async <T,>(
    method: TradingWriteMethod,
    params: Record<string, unknown>,
    done?: string,
    /** Says why it was refused, in place of this form's own line. */
    refused: (text: string) => void = setProblem,
  ): Promise<T | undefined> => {
    setProblem(null)
    try {
      const result = await vault.run<T>(method, params)
      if (done) toast.success(done)
      return result ?? ({} as T)
    } catch (err) {
      if (!isSignCancelled(err)) refused(errorText(err))
      return undefined
    }
  }
  return { act, problem, pending: vault.pending }
}

function Problem({ text }: { text: string | null }) {
  return text ? (
    <p role="alert" className="text-small text-danger" data-testid="trd-wallet-problem">
      {text}
    </p>
  ) : null
}

function Labeled({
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

function Secret({
  id,
  label,
  value,
  onChange,
  bad,
  hint,
  fresh,
  foreign,
}: {
  id: string
  label: string
  value: string
  onChange: (text: string) => void
  bad?: boolean
  hint?: string
  /** A password being chosen, not one that exists: a manager offers to make one, not to fill one. */
  fresh?: boolean
  /** Not this site's password (a keystore file's): a manager neither fills nor saves it. */
  foreign?: boolean
}) {
  return (
    <Labeled id={id} label={label} hint={hint}>
      <Input
        id={id}
        type="password"
        autoComplete={foreign ? 'off' : fresh ? 'new-password' : 'current-password'}
        value={value}
        aria-invalid={bad || undefined}
        onChange={(e) => onChange(e.target.value)}
      />
    </Labeled>
  )
}

function Area({
  id,
  value,
  onChange,
  readOnly,
  rows = 4,
}: {
  id: string
  value: string
  onChange?: (text: string) => void
  readOnly?: boolean
  rows?: number
}) {
  return (
    <textarea
      id={id}
      className={`${fieldVariants({ size: 'md' })} trd-mono h-auto py-2`}
      rows={rows}
      autoComplete="off"
      autoCapitalize="off"
      spellCheck={false}
      readOnly={readOnly}
      value={value}
      onChange={(e) => onChange?.(e.target.value)}
    />
  )
}

/** A key or keystore that came back: on screen until hidden, and nowhere else. */
function Revealed({
  label,
  text,
  warning = t('webTrading.walletSecretWarning'),
  onHide,
  onGone = onHide,
  mayHide = () => true,
}: {
  label: string
  text: string
  warning?: string
  onHide: () => void
  /** It went off the screen by itself; without this, as if it was hidden. */
  onGone?: () => void
  /** Whether the press on Hide was meant for it, where the key cannot be shown again. */
  mayHide?: () => boolean
}) {
  const id = useId()
  // A key is not left on a screen nobody is looking at: it goes when the
  // page is hidden (another tab, another app, a locked phone) and after two
  // minutes. Showing it again is signed again.
  const take = useRef(onGone)
  useEffect(() => {
    take.current = onGone
  })
  useEffect(() => {
    const gone = () => take.current()
    const left = () => {
      if (document.visibilityState === 'hidden') gone()
    }
    const timer = window.setTimeout(gone, WALLET_SECRET_SHOWN_MS)
    document.addEventListener('visibilitychange', left)
    window.addEventListener('pagehide', gone)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', left)
      window.removeEventListener('pagehide', gone)
    }
  }, [])
  return (
    <div className="flex flex-col gap-2" data-testid="trd-wallet-secret">
      <Warning>{warning}</Warning>
      <Labeled id={id} label={label}>
        <Area id={id} value={text} readOnly rows={6} />
      </Labeled>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() =>
            void navigator.clipboard
              ?.writeText(text)
              .then(() => toast.success(t('webTrading.walletCopied')))
              .catch(() => toast.error(t('webTrading.walletCopyFailed')))
          }
        >
          {t('webTrading.walletCopy')}
        </Button>
        <Button type="button" variant="outline" size="sm" onClick={() => mayHide() && onHide()}>
          {t('webTrading.walletHide')}
        </Button>
      </div>
    </div>
  )
}

type UnlockChoice = '' | 'auto' | 'manual'

function ModeField({
  id,
  value,
  onChange,
  withDefault,
}: {
  id: string
  value: UnlockChoice
  onChange: (mode: UnlockChoice) => void
  withDefault: boolean
}) {
  return (
    <Labeled id={id} label={t('webTrading.vaultMode')} hint={t('webTrading.vaultModeHint')}>
      <select
        id={id}
        className="field trd-select"
        value={value}
        onChange={(e) => onChange(e.target.value as UnlockChoice)}
      >
        {withDefault ? <option value="">{t('webTrading.vaultModeDefault')}</option> : null}
        <option value="auto">{t('webTrading.vaultModeAuto')}</option>
        <option value="manual">{t('webTrading.vaultModeManual')}</option>
      </select>
    </Labeled>
  )
}

/** A new password and its repeat: null until both are long enough and equal. */
export function newPassword(first: string, second: string): string | null {
  return first.length >= VAULT_PASSWORD_MIN && first === second ? first : null
}

/** Creates the vault. Shown where the page says there is none. */
export function VaultSetupForm() {
  const id = useId()
  const [first, setFirst] = useState('')
  const [second, setSecond] = useState('')
  const [mode, setMode] = useState<UnlockChoice>('')
  const { act, problem, pending } = useAct()
  const password = newPassword(first, second)
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!password || pending) return
    setFirst('')
    setSecond('')
    void act(
      'wallet.setup',
      { password, ...(mode ? { unlockMode: mode } : {}) },
      t('webTrading.vaultCreated'),
    )
  }
  return (
    <form
      onSubmit={submit}
      className="flex w-full max-w-xs flex-col gap-3 text-left"
      data-testid="trd-vault-setup"
    >
      <Secret
        id={`${id}-pw`}
        label={t('webTrading.vaultNewPassword')}
        fresh
        value={first}
        onChange={setFirst}
        bad={first !== '' && first.length < VAULT_PASSWORD_MIN}
        hint={t('webTrading.vaultPasswordHint', { min: VAULT_PASSWORD_MIN })}
      />
      <Secret
        id={`${id}-pw2`}
        label={t('webTrading.vaultRepeatPassword')}
        fresh
        value={second}
        onChange={setSecond}
        bad={second !== '' && second !== first}
      />
      <ModeField id={`${id}-mode`} value={mode} onChange={setMode} withDefault />
      <Problem text={problem} />
      <Button type="submit" variant="primary" disabled={!password || pending}>
        {pending ? t('webTrading.swapSending') : t('webTrading.vaultCreate')}
      </Button>
    </form>
  )
}

export interface Batch {
  batchId: string
  count: number
}

/** What a bulk write said in words: the lines of an import, or why it was refused. */
export interface BulkSaid {
  form: 'create' | 'import'
  text: string
  refused?: boolean
}

/**
 * What a bulk create or import answers goes to the page, not to the form that
 * asked: the first wallets take the place of that form, often before the
 * answer is here.
 */
export interface Bulk {
  said: BulkSaid | null
  onSaid: (said: BulkSaid | null) => void
  onBatch: (batch: Batch) => void
  /** One more bulk write is on its way (1), or one has its answer (-1). */
  onSending?: (change: 1 | -1) => void
}

/** Hands *onSaid* the words, and toasts them when the form they belong to is not on screen. */
function useSay(onSaid: Bulk['onSaid']): (said: BulkSaid) => void {
  const here = useRef(false)
  useEffect(() => {
    here.current = true
    return () => {
      here.current = false
    }
  }, [])
  return (said) => {
    onSaid(said)
    if (!here.current) (said.refused ? toast.error : toast.success)(said.text)
  }
}

function refusal(said: BulkSaid | null, form: BulkSaid['form']): string | null {
  return said?.refused && said.form === form ? said.text : null
}

/**
 * The keys of the wallets a batch just made, for as long as the gateway holds
 * them, each time for the vault password. What takes them off the screen by
 * itself leads back to the password; only the owner ends the batch.
 */
export function BatchKeys({ batch, onDone }: { batch: Batch; onDone: () => void }) {
  const id = useId()
  const [password, setPassword] = useState('')
  const [shown, setShown] = useState<string | null>(null)
  const { act, problem, pending } = useAct()
  // It takes the place of a form or of another view, and the keys that of its own form: a
  // press meant for what was there closes nothing.
  const stood = useStood(`${batch.batchId}:${shown !== null}`)
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!password || pending) return
    const secret = password
    setPassword('')
    const result = await act<{
      wallets?: { address?: string; privateKey?: string; mnemonic?: string }[]
    }>('wallet.exportBatch', { batchId: batch.batchId, password: secret })
    // Keys that come when nobody is looking are not put up: the password asks for them again.
    if (!result || document.visibilityState === 'hidden') return
    setShown(
      (result.wallets ?? [])
        .map((w) => [w.address, w.privateKey, w.mnemonic].filter(Boolean).join('\n'))
        .join('\n\n'),
    )
  }
  if (shown !== null)
    return (
      <Revealed
        label={t('webTrading.walletBatchKeys')}
        text={shown}
        warning={t('webTrading.walletBatchWarning')}
        onHide={onDone}
        onGone={() => setShown(null)}
        mayHide={stood}
      />
    )
  return (
    <form onSubmit={submit} className="flex flex-col gap-3" data-testid="trd-wallet-batch">
      <p className="trd-note">{tPlural('webTrading.walletBatchMade', batch.count)}</p>
      <Secret
        id={`${id}-pw`}
        label={t('webTrading.vaultPassword')}
        value={password}
        onChange={setPassword}
      />
      <Problem text={problem} />
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="primary" disabled={!password || pending}>
          {pending ? t('webTrading.swapSending') : t('webTrading.walletBatchShow')}
        </Button>
        <Button type="button" variant="ghost" onClick={() => stood() && onDone()}>
          {t('webTrading.walletBatchSkip')}
        </Button>
      </div>
    </form>
  )
}

/** A count typed in a field: a whole number from 1 to `max`, or null. */
export function wholeCount(text: string, max: number): number | null {
  const v = text.trim()
  if (!/^\d{1,4}$/.test(v)) return null
  const n = Number(v)
  return n >= 1 && n <= max ? n : null
}

export function CreateWalletForm({ said, onSaid, onBatch, onSending }: Bulk) {
  const id = useId()
  const [label, setLabel] = useState('')
  const [countText, setCountText] = useState('1')
  const { act, problem, pending } = useAct()
  const say = useSay(onSaid)
  const count = wholeCount(countText, WALLET_BATCH_MAX)
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (count === null || pending) return
    onSaid(null)
    const name = label.trim()
    if (count === 1) {
      const made = await act('wallet.create', { label: name }, t('webTrading.walletCreated'))
      if (made) setLabel('')
      return
    }
    onSending?.(1)
    const made = await act<{ batchId?: string; wallets?: unknown[] }>(
      'wallet.createBatch',
      { count, label: name },
      undefined,
      (text) => say({ form: 'create', text, refused: true }),
    )
    onSending?.(-1)
    if (!made) return
    setLabel('')
    setCountText('1')
    if (made.batchId) onBatch({ batchId: made.batchId, count: made.wallets?.length ?? count })
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-3" data-testid="trd-wallet-create">
      <Labeled id={`${id}-label`} label={t('webTrading.walletName')}>
        <Input
          id={`${id}-label`}
          autoComplete="off"
          maxLength={64}
          value={label}
          onChange={(e) => setLabel(e.target.value)}
        />
      </Labeled>
      <Labeled
        id={`${id}-count`}
        label={t('webTrading.walletCount')}
        hint={t('webTrading.walletCountHint', { max: WALLET_BATCH_MAX })}
      >
        <Input
          id={`${id}-count`}
          inputMode="numeric"
          autoComplete="off"
          value={countText}
          aria-invalid={count === null || undefined}
          onChange={(e) => setCountText(e.target.value)}
        />
      </Labeled>
      <Problem text={problem ?? refusal(said, 'create')} />
      <Button type="submit" variant="primary" disabled={count === null || pending}>
        {pending
          ? t('webTrading.swapSending')
          : tPlural('webTrading.walletCreateSubmit', count ?? 1)}
      </Button>
    </form>
  )
}

/** The private keys typed in a box, one a line; blank lines are not keys. */
export function keyRows(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
}

interface ImportRow {
  index: number
  status: 'imported' | 'exists' | 'invalid' | 'skipped'
}

/** What a batch import did, by line number; a key is never repeated back. */
export function importSummary(rows: readonly ImportRow[]): string {
  const of = (status: ImportRow['status']) => rows.filter((r) => r.status === status)
  const parts = [tPlural('webTrading.walletImported', of('imported').length)]
  if (of('exists').length)
    parts.push(t('webTrading.walletImportExists', { count: of('exists').length }))
  for (const status of ['invalid', 'skipped'] as const) {
    const hit = of(status)
    if (hit.length === 0) continue
    parts.push(
      t(
        status === 'invalid' ? 'webTrading.walletImportInvalid' : 'webTrading.walletImportSkipped',
        { lines: hit.map((r) => r.index + 1).join(', ') },
      ),
    )
  }
  return parts.join(' ')
}

type ImportKind = 'keys' | 'keystore'

export function ImportWalletForm({ said, onSaid, onSending }: Omit<Bulk, 'onBatch'>) {
  const id = useId()
  const [kind, setKind] = useState<ImportKind>('keys')
  const [keys, setKeys] = useState('')
  const [keystore, setKeystore] = useState('')
  const [keystorePassword, setKeystorePassword] = useState('')
  const [label, setLabel] = useState('')
  const { act, problem, pending } = useAct()
  const say = useSay(onSaid)
  const rows = keyRows(keys)
  const tooMany = rows.length > WALLET_IMPORT_MAX
  const ready =
    kind === 'keys' ? rows.length > 0 && !tooMany : keystore.trim() !== '' && !!keystorePassword
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!ready || pending) return
    const name = label.trim()
    onSaid(null)
    // What was typed leaves this form as it is sent: a closed sheet asks again.
    setKeys('')
    setKeystore('')
    setKeystorePassword('')
    if (kind === 'keystore') {
      const made = await act(
        'wallet.import',
        { keystoreJson: keystore.trim(), keystorePassword, label: name },
        t('webTrading.walletImportedOne'),
      )
      if (made) setLabel('')
      return
    }
    if (rows.length === 1) {
      const made = await act(
        'wallet.import',
        { privateKey: rows[0], label: name },
        t('webTrading.walletImportedOne'),
      )
      if (made) setLabel('')
      return
    }
    onSending?.(1)
    const made = await act<{ results?: ImportRow[] }>(
      'wallet.importBatch',
      { privateKeys: rows, label: name },
      undefined,
      (text) => say({ form: 'import', text, refused: true }),
    )
    onSending?.(-1)
    if (!made) return
    setLabel('')
    say({ form: 'import', text: importSummary(made.results ?? []) })
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-3" data-testid="trd-wallet-import">
      <Labeled id={`${id}-kind`} label={t('webTrading.walletImportFrom')}>
        <select
          id={`${id}-kind`}
          className="field trd-select"
          value={kind}
          onChange={(e) => setKind(e.target.value as ImportKind)}
        >
          <option value="keys">{t('webTrading.walletImportKeys')}</option>
          <option value="keystore">{t('webTrading.walletImportKeystore')}</option>
        </select>
      </Labeled>
      {kind === 'keys' ? (
        <Labeled
          id={`${id}-keys`}
          label={t('webTrading.walletKeys')}
          hint={t('webTrading.walletKeysHint', { max: WALLET_IMPORT_MAX })}
        >
          <Area id={`${id}-keys`} value={keys} onChange={setKeys} />
        </Labeled>
      ) : (
        <>
          <Labeled id={`${id}-json`} label={t('webTrading.walletKeystore')}>
            <Area id={`${id}-json`} value={keystore} onChange={setKeystore} />
          </Labeled>
          <Secret
            id={`${id}-kpw`}
            label={t('webTrading.walletKeystorePassword')}
            foreign
            value={keystorePassword}
            onChange={setKeystorePassword}
          />
        </>
      )}
      <Labeled id={`${id}-label`} label={t('webTrading.walletName')}>
        <Input
          id={`${id}-label`}
          autoComplete="off"
          maxLength={64}
          value={label}
          onChange={(e) => setLabel(e.target.value)}
        />
      </Labeled>
      {tooMany ? (
        <Problem text={t('webTrading.walletKeysTooMany', { max: WALLET_IMPORT_MAX })} />
      ) : null}
      <Problem text={problem ?? refusal(said, 'import')} />
      {said?.form === 'import' && !said.refused ? (
        <p className="trd-note" role="status" data-testid="trd-wallet-import-summary">
          {said.text}
        </p>
      ) : null}
      <Button type="submit" variant="primary" disabled={!ready || pending}>
        {pending ? t('webTrading.swapSending') : t('webTrading.walletImportSubmit')}
      </Button>
      <p className="trd-note">{t('webTrading.walletImportNote')}</p>
    </form>
  )
}

/** Create and import, side by side: also what the page offers when there is no wallet yet. */
export function AddWallets(bulk: Bulk) {
  return (
    <div className="grid w-full gap-4 md:grid-cols-2" data-testid="trd-wallet-add">
      <Card padding="md" className="flex flex-col gap-3 text-left">
        <CardHeader title={t('webTrading.walletCreateTitle')} />
        <CreateWalletForm {...bulk} />
      </Card>
      <Card padding="md" className="flex flex-col gap-3 text-left">
        <CardHeader title={t('webTrading.walletImportTitle')} />
        <ImportWalletForm {...bulk} />
      </Card>
    </div>
  )
}

function RenameForm({ wallet, onDone }: { wallet: Wallet; onDone: () => void }) {
  const id = useId()
  const [label, setLabel] = useState(wallet.label)
  const { act, problem, pending } = useAct()
  const name = label.trim()
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!name || name === wallet.label || pending) return
    const made = await act(
      'wallet.rename',
      { address: wallet.address, label: name },
      t('webTrading.walletRenamed'),
    )
    if (made) onDone()
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-2" data-testid="trd-wallet-rename">
      <Labeled id={id} label={t('webTrading.walletNewName')}>
        <Input
          id={id}
          autoComplete="off"
          maxLength={64}
          value={label}
          onChange={(e) => setLabel(e.target.value)}
        />
      </Labeled>
      <Problem text={problem} />
      <div className="flex flex-wrap gap-2">
        <Button
          type="submit"
          variant="primary"
          size="sm"
          disabled={!name || name === wallet.label || pending}
        >
          {t('webTrading.walletSave')}
        </Button>
        <Button type="button" variant="ghost" size="sm" onClick={onDone}>
          {t('webTrading.walletCancel')}
        </Button>
      </div>
    </form>
  )
}

type ExportFormat = 'keystore' | 'privateKey'

function ExportForm({ wallet, onDone }: { wallet: Wallet; onDone: () => void }) {
  const id = useId()
  const [format, setFormat] = useState<ExportFormat>('keystore')
  const [password, setPassword] = useState('')
  const [shown, setShown] = useState<string | null>(null)
  const { act, problem, pending } = useAct()
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!password || pending) return
    const secret = password
    setPassword('')
    const result = await act<{ keystoreJson?: string; privateKey?: string }>('wallet.export', {
      address: wallet.address,
      format,
      password: secret,
    })
    if (result) setShown(result.privateKey ?? result.keystoreJson ?? '')
  }
  if (shown !== null)
    return (
      <Revealed
        label={t(
          format === 'privateKey' ? 'webTrading.walletPrivateKey' : 'webTrading.walletKeystore',
        )}
        text={shown}
        onHide={onDone}
      />
    )
  return (
    <form onSubmit={submit} className="flex flex-col gap-2" data-testid="trd-wallet-export">
      <Labeled id={`${id}-format`} label={t('webTrading.walletExportFormat')}>
        <select
          id={`${id}-format`}
          className="field trd-select"
          value={format}
          onChange={(e) => setFormat(e.target.value as ExportFormat)}
        >
          <option value="keystore">{t('webTrading.walletExportKeystore')}</option>
          <option value="privateKey">{t('webTrading.walletExportPrivateKey')}</option>
        </select>
      </Labeled>
      {format === 'privateKey' ? <Warning>{t('webTrading.walletExportWarning')}</Warning> : null}
      <Secret
        id={`${id}-pw`}
        label={t('webTrading.vaultPassword')}
        value={password}
        onChange={setPassword}
      />
      <Problem text={problem} />
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="primary" size="sm" disabled={!password || pending}>
          {pending ? t('webTrading.swapSending') : t('webTrading.walletExportSubmit')}
        </Button>
        <Button type="button" variant="ghost" size="sm" onClick={onDone}>
          {t('webTrading.walletCancel')}
        </Button>
      </div>
    </form>
  )
}

function RemoveForm({
  wallets,
  onDone,
}: {
  wallets: readonly Wallet[]
  /** `removed` is true once the gateway took the removal. */
  onDone: (removed: boolean) => void
}) {
  const id = useId()
  const [password, setPassword] = useState('')
  const { act, problem, pending } = useAct()
  const tooMany = wallets.length > WALLET_REMOVE_MAX
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!password || pending || tooMany || wallets.length === 0) return
    const secret = password
    setPassword('')
    const made =
      wallets.length === 1
        ? await act(
            'wallet.remove',
            { address: wallets[0]?.address, password: secret },
            tPlural('webTrading.walletRemoved', 1),
          )
        : await act(
            'wallet.removeBatch',
            { addresses: wallets.map((w) => w.address), password: secret },
            tPlural('webTrading.walletRemoved', wallets.length),
          )
    if (made) onDone(true)
  }
  return (
    <Card asChild padding="md">
      <form onSubmit={submit} className="flex flex-col gap-3" data-testid="trd-wallet-remove">
        <CardHeader title={tPlural('webTrading.walletRemoveTitle', wallets.length)} />
        <Warning>{t('webTrading.walletRemoveWarning')}</Warning>
        <ul className="flex flex-col gap-1">
          {wallets.map((w) => (
            <li key={w.address} className="trd-note">
              <span className="font-medium">{clampText(w.label, 40)}</span>{' '}
              <span className="trd-mono break-all">{w.address}</span>
            </li>
          ))}
        </ul>
        {tooMany ? (
          <Problem text={t('webTrading.walletRemoveTooMany', { max: WALLET_REMOVE_MAX })} />
        ) : null}
        <Secret
          id={`${id}-pw`}
          label={t('webTrading.vaultPassword')}
          value={password}
          onChange={setPassword}
        />
        <Problem text={problem} />
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="danger" disabled={!password || pending || tooMany}>
            {pending
              ? t('webTrading.swapSending')
              : tPlural('webTrading.walletRemoveSubmit', wallets.length)}
          </Button>
          <Button type="button" variant="ghost" onClick={() => onDone(false)}>
            {t('webTrading.walletCancel')}
          </Button>
        </div>
      </form>
    </Card>
  )
}

type RowPanel = 'rename' | 'export' | null

function WalletRow({
  wallet,
  picked,
  onPick,
}: {
  wallet: Wallet
  picked: boolean
  onPick: (picked: boolean) => void
}) {
  const [panel, setPanel] = useState<RowPanel>(null)
  const { act, problem, pending } = useAct()
  const name = clampText(wallet.label, 40)
  return (
    <li
      className="flex flex-col gap-2 border-b border-border py-3 last:border-b-0"
      data-testid="trd-wallet"
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <input
          type="checkbox"
          checked={picked}
          aria-label={t('webTrading.walletPick', { name })}
          onChange={(e) => onPick(e.target.checked)}
        />
        <span className="flex min-w-0 flex-1 flex-col">
          <span className="flex items-center gap-2 font-medium">
            <span className="truncate">{name}</span>
            {wallet.primary ? <Badge tone="accent">{t('webTrading.primary')}</Badge> : null}
          </span>
          <span className="trd-note trd-mono break-all">{wallet.address}</span>
        </span>
        <span className="flex flex-wrap items-center gap-2">
          <Button type="button" variant="ghost" size="sm" onClick={() => setPanel('rename')}>
            {t('webTrading.walletRename')}
          </Button>
          {wallet.primary ? null : (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={pending}
              onClick={() =>
                void act(
                  'wallet.setPrimary',
                  { address: wallet.address },
                  t('webTrading.walletPrimarySet'),
                )
              }
            >
              {t('webTrading.walletMakePrimary')}
            </Button>
          )}
          <Button type="button" variant="ghost" size="sm" onClick={() => setPanel('export')}>
            {t('webTrading.walletExport')}
          </Button>
        </span>
      </div>
      <Problem text={problem} />
      {panel === 'rename' ? (
        <RenameForm wallet={wallet} onDone={() => setPanel(null)} />
      ) : panel === 'export' ? (
        <ExportForm wallet={wallet} onDone={() => setPanel(null)} />
      ) : null}
    </li>
  )
}

function ChangePasswordForm() {
  const id = useId()
  const [current, setCurrent] = useState('')
  const [first, setFirst] = useState('')
  const [second, setSecond] = useState('')
  const { act, problem, pending } = useAct()
  const next = newPassword(first, second)
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!current || !next || pending) return
    const password = current
    setCurrent('')
    setFirst('')
    setSecond('')
    void act(
      'wallet.changePassword',
      { password, newPassword: next },
      t('webTrading.vaultPasswordChanged'),
    )
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-3" data-testid="trd-vault-password">
      <Secret
        id={`${id}-cur`}
        label={t('webTrading.vaultCurrentPassword')}
        value={current}
        onChange={setCurrent}
      />
      <Secret
        id={`${id}-new`}
        label={t('webTrading.vaultNewPassword')}
        fresh
        value={first}
        onChange={setFirst}
        bad={first !== '' && first.length < VAULT_PASSWORD_MIN}
        hint={t('webTrading.vaultPasswordHint', { min: VAULT_PASSWORD_MIN })}
      />
      <Secret
        id={`${id}-new2`}
        label={t('webTrading.vaultRepeatPassword')}
        fresh
        value={second}
        onChange={setSecond}
        bad={second !== '' && second !== first}
      />
      <Problem text={problem} />
      <Button type="submit" variant="primary" disabled={!current || !next || pending}>
        {pending ? t('webTrading.swapSending') : t('webTrading.vaultChangePassword')}
      </Button>
    </form>
  )
}

function UnlockModeForm({ current }: { current: 'auto' | 'manual' | undefined }) {
  const id = useId()
  const [mode, setMode] = useState<UnlockChoice>(current === 'auto' ? 'manual' : 'auto')
  const [password, setPassword] = useState('')
  const { act, problem, pending } = useAct()
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!password || !mode || mode === current || pending) return
    const secret = password
    setPassword('')
    void act('wallet.setUnlockMode', { mode, password: secret }, t('webTrading.vaultModeSet'))
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-3" data-testid="trd-vault-mode">
      {current ? (
        <p className="trd-note">
          {t('webTrading.vaultModeNow', {
            mode: t(current === 'auto' ? 'webTrading.vaultModeAuto' : 'webTrading.vaultModeManual'),
          })}
        </p>
      ) : null}
      <ModeField id={`${id}-mode`} value={mode} onChange={setMode} withDefault={false} />
      <Secret
        id={`${id}-pw`}
        label={t('webTrading.vaultPassword')}
        value={password}
        onChange={setPassword}
      />
      <Problem text={problem} />
      <Button type="submit" variant="primary" disabled={!password || mode === current || pending}>
        {pending ? t('webTrading.swapSending') : t('webTrading.vaultModeSubmit')}
      </Button>
    </form>
  )
}

export function WalletsView({
  wallets,
  vault,
  bulk,
}: {
  wallets: readonly Wallet[]
  vault: WalletStatus | undefined
  bulk: Bulk
}) {
  const [picked, setPicked] = useState<readonly string[]>([])
  const [removing, setRemoving] = useState(false)
  // A wallet removed elsewhere is no longer picked.
  const chosen = wallets.filter((w) => picked.some((a) => sameAddress(a, w.address)))
  return (
    <div className="flex flex-col gap-4" data-testid="trd-wallets">
      <Card padding="md" className="flex flex-col gap-2">
        <CardHeader
          title={t('webTrading.viewWallets')}
          action={
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={chosen.length === 0}
              onClick={() => setRemoving(true)}
            >
              {chosen.length === 0
                ? t('webTrading.walletRemoveIdle')
                : tPlural('webTrading.walletRemoveSubmit', chosen.length)}
            </Button>
          }
        />
        <ul className="flex flex-col">
          {wallets.map((w) => (
            <WalletRow
              key={w.address}
              wallet={w}
              picked={chosen.includes(w)}
              onPick={(on) => {
                if (!on) setRemoving(false)
                setPicked((prev) =>
                  on
                    ? [...prev.filter((a) => !sameAddress(a, w.address)), w.address]
                    : prev.filter((a) => !sameAddress(a, w.address)),
                )
              }}
            />
          ))}
        </ul>
      </Card>
      {removing && chosen.length > 0 ? (
        <RemoveForm
          wallets={chosen}
          onDone={(removed) => {
            setRemoving(false)
            if (removed) setPicked([])
          }}
        />
      ) : null}
      <AddWallets {...bulk} />
      <div className="grid gap-4 md:grid-cols-2">
        <Card padding="md" className="flex flex-col gap-3">
          <CardHeader title={t('webTrading.vaultPasswordTitle')} />
          <ChangePasswordForm />
        </Card>
        <Card padding="md" className="flex flex-col gap-3">
          <CardHeader title={t('webTrading.vaultModeTitle')} />
          <UnlockModeForm current={vault?.unlockMode} />
        </Card>
      </div>
    </div>
  )
}
