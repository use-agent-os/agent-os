import { AlertTriangle, ArrowRight, Fingerprint, KeyRound, Loader2, Tag } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { useRpc } from '@/app/providers'
import { t, type MessageKey } from '@/i18n'
import '@/i18n/en/webConnection'
import { noteSignedIn, useDeviceGate } from '@/lib/device-gate'
import {
  DeviceAuthError,
  pairPasskey,
  passkeysSupported,
  prepareChallenge,
  signInWithPasskey,
  type DeviceAuthCode,
  type PasskeyChallenge,
} from '@/lib/device-webauthn'
import { useIntegrityAlerts } from '@/lib/integrity-alerts'
import { Button } from '@/web/components/ui/button'
import { Input } from '@/web/components/ui/input'

/** A challenge is good for two minutes; a held one is replaced well before that. */
const CHALLENGE_REFRESH_MS = 90_000

const ERRORS: Record<DeviceAuthCode, MessageKey> = {
  unsupported: 'webConnection.deviceErrUnsupported',
  cancelled: 'webConnection.deviceErrCancelled',
  unavailable: 'webConnection.deviceErrUnavailable',
  origin: 'webConnection.deviceErrOrigin',
  code_invalid: 'webConnection.deviceErrCode',
  challenge: 'webConnection.deviceErrChallenge',
  key_format: 'webConnection.deviceErrKeyFormat',
  already_paired: 'webConnection.deviceErrAlreadyPaired',
  key_revoked: 'webConnection.deviceErrKeyRevoked',
  full: 'webConnection.deviceErrFull',
  not_saved: 'webConnection.deviceErrNotSaved',
  vault_locked: 'webConnection.deviceErrVaultLocked',
  not_paired: 'webConnection.deviceErrNotPaired',
  rate_limited: 'webConnection.deviceErrRateLimited',
  network: 'webConnection.deviceErrNetwork',
  failed: 'webConnection.deviceErrFailed',
}

function errorKey(err: unknown): MessageKey {
  return ERRORS[err instanceof DeviceAuthError ? err.code : 'failed']
}

/** Spaces and dashes are how a code is read out; the gateway wants the eight characters. */
function cleanCode(value: string): string {
  return value
    .toUpperCase()
    .replace(/[^A-Z2-7]/g, '')
    .slice(0, 8)
}

/**
 * Full-page screen for a gateway that only accepts paired devices from
 * another machine (docs/remote-access.md#paired-devices). The gateway let
 * this connection in to pair and nothing else, so the workspace behind it
 * would only show refusals.
 *
 * Signing in and pairing are both one tap on a passkey prompt. The
 * challenge is fetched when the screen opens and kept fresh, so the tap
 * goes straight to the prompt; after any attempt a new one is fetched, and
 * a dismissed prompt can simply be tapped again.
 */
export function DeviceScreen() {
  const rpc = useRpc()
  const sessionNotSent = useDeviceGate((s) => s.sessionNotSent)
  // The gateway's last word to a paired browser it cut off.
  const altered = useIntegrityAlerts((s) => s.alerts.some((a) => a.kind === 'devices'))
  const supported = passkeysSupported()
  const [mode, setMode] = useState<'signin' | 'pair'>('signin')
  const [code, setCode] = useState('')
  const [label, setLabel] = useState(t('webConnection.deviceLabelDefault'))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<MessageKey | null>(null)
  const [paired, setPaired] = useState(false)
  const prepared = useRef<PasskeyChallenge | null>(null)
  const [ready, setReady] = useState(false)

  /** Fetch a challenge; the one held stays usable until the new one lands. */
  const load = useCallback(
    () =>
      prepareChallenge().then(
        (challenge) => {
          prepared.current = challenge
          setReady(true)
        },
        (err: unknown) => {
          // Not being able to pair at all is worth saying before anybody taps.
          if (
            err instanceof DeviceAuthError &&
            (err.code === 'unavailable' || err.code === 'origin')
          ) {
            setError(errorKey(err))
          }
        },
      ),
    [],
  )

  /** After an attempt: the held challenge is spent, fetch another. */
  const refresh = useCallback(async () => {
    prepared.current = null
    setReady(false)
    await load()
  }, [load])

  useEffect(() => {
    if (!supported) return
    void load()
    const timer = setInterval(() => void load(), CHALLENGE_REFRESH_MS)
    return () => clearInterval(timer)
  }, [supported, load])

  /** The held challenge, used once. Null: none arrived yet, the tap has to come again. */
  const take = (): PasskeyChallenge | null => {
    const held = prepared.current
    prepared.current = null
    setReady(false)
    return held && held.expiresAt > Date.now() ? held : null
  }

  const signIn = async () => {
    const challenge = take()
    if (!challenge) {
      setError('webConnection.deviceErrChallenge')
      void refresh()
      return
    }
    setBusy(true)
    setError(null)
    try {
      const { deviceToken } = await signInWithPasskey(challenge)
      noteSignedIn()
      // The cookie rides the next upgrade request.
      rpc.reconnect({ force: true, ...(deviceToken ? { deviceToken } : {}) })
    } catch (err) {
      setError(errorKey(err))
      void refresh()
    } finally {
      setBusy(false)
    }
  }

  const pair = async (e: FormEvent) => {
    e.preventDefault()
    if (code.length !== 8) return
    const challenge = take()
    if (!challenge) {
      setError('webConnection.deviceErrChallenge')
      void refresh()
      return
    }
    setBusy(true)
    setError(null)
    try {
      await pairPasskey(challenge, code, label)
      setPaired(true)
      setCode('')
      setMode('signin')
    } catch (err) {
      setError(errorKey(err))
    } finally {
      setBusy(false)
      void refresh()
    }
  }

  const alert = !supported
    ? t('webConnection.deviceErrUnsupported')
    : error
      ? t(error)
      : sessionNotSent
        ? t('webConnection.deviceSessionNotSent')
        : null

  return (
    <main
      id="main-content"
      className="bg-atmosphere relative flex min-h-dvh items-center justify-center overflow-hidden bg-surface-0 p-4 text-text"
    >
      <section
        aria-labelledby="device-title"
        className="anim-enter relative flex w-full max-w-[420px] flex-col gap-5 rounded-2xl border border-border bg-surface-1 p-7 shadow-overlay max-sm:p-5"
      >
        <div className="flex flex-col items-start gap-4">
          <span
            aria-hidden
            className="grid size-11 place-items-center rounded-xl border border-border-strong bg-surface-2 shadow-highlight"
          >
            <Fingerprint className="size-5 text-accent" />
          </span>
          <div className="flex flex-col gap-1.5">
            <h1 id="device-title" className="text-title">
              {mode === 'pair'
                ? t('webConnection.devicePairTitle')
                : t('webConnection.deviceTitle')}
            </h1>
            <p className="text-pretty text-text-muted">
              {mode === 'pair' ? t('webConnection.devicePairBody') : t('webConnection.deviceBody')}
            </p>
          </div>
        </div>
        {altered ? (
          <p className="text-pretty rounded-card border border-danger/30 bg-danger/[0.07] px-3 py-2.5">
            {t('webConnection.deviceListAltered')}
          </p>
        ) : null}
        {alert ? (
          <p
            role="alert"
            className="anim-fade-in flex items-start gap-2.5 rounded-card border border-danger/30 bg-danger/[0.07] px-3 py-2.5"
          >
            <AlertTriangle
              className="mt-0.5 size-4 shrink-0 text-danger"
              aria-hidden
              data-status-icon
            />
            <span className="min-w-0">{alert}</span>
          </p>
        ) : paired && mode === 'signin' ? (
          <p role="status" className="text-small text-text-muted">
            {t('webConnection.devicePaired')}
          </p>
        ) : null}
        {mode === 'signin' ? (
          <Button
            type="button"
            variant="primary"
            size="lg"
            className="w-full"
            disabled={!supported || busy || !ready}
            aria-busy={busy || undefined}
            onClick={() => void signIn()}
          >
            {busy ? <Loader2 className="animate-spin" aria-hidden /> : <Fingerprint aria-hidden />}
            {busy ? t('webConnection.deviceSigningIn') : t('webConnection.deviceSignIn')}
          </Button>
        ) : (
          <form onSubmit={(e) => void pair(e)} className="flex flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              <label htmlFor="device-code" className="text-label">
                {t('webConnection.deviceCode')}
              </label>
              <Input
                id="device-code"
                aria-describedby="device-code-help"
                size="lg"
                icon={<KeyRound />}
                autoComplete="one-time-code"
                autoCapitalize="characters"
                spellCheck={false}
                autoFocus
                value={code.length > 4 ? `${code.slice(0, 4)}-${code.slice(4)}` : code}
                onChange={(e) => setCode(cleanCode(e.target.value))}
                disabled={!supported || busy}
                className="font-mono tracking-[0.2em]"
              />
              <span id="device-code-help" className="text-small text-text-muted">
                {t('webConnection.deviceCodeHelp')}
              </span>
            </div>
            <div className="flex flex-col gap-1.5">
              <label htmlFor="device-label" className="text-label">
                {t('webConnection.deviceLabel')}
              </label>
              <Input
                id="device-label"
                size="lg"
                icon={<Tag />}
                maxLength={48}
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                disabled={!supported || busy}
              />
            </div>
            <Button
              type="submit"
              variant="primary"
              size="lg"
              className="w-full"
              disabled={!supported || busy || !ready || code.length !== 8}
              aria-busy={busy || undefined}
            >
              {busy ? t('webConnection.devicePairing') : t('webConnection.devicePairSubmit')}
              <ArrowRight aria-hidden />
            </Button>
          </form>
        )}
        <p className="flex flex-wrap items-center gap-x-2 gap-y-1 border-t border-border pt-4 text-small text-text-muted">
          <span>
            {mode === 'signin'
              ? t('webConnection.deviceNotPairedYet')
              : t('webConnection.deviceAlreadyPaired')}
          </span>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={() => {
              setError(null)
              setMode(mode === 'signin' ? 'pair' : 'signin')
            }}
          >
            {mode === 'signin'
              ? t('webConnection.deviceSwitchToPair')
              : t('webConnection.deviceSwitchToSignIn')}
          </Button>
        </p>
      </section>
    </main>
  )
}
