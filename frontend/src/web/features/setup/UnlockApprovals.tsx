import { Lock, LockOpen } from 'lucide-react'
import { useEffect, useId, useState } from 'react'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webSetup'
import { unlockState, useOperatorStanding } from '@/lib/operator-standing'
import {
  operatorAuthFor,
  reauthenticate,
  readOperatorSecret,
  storeOperatorProof,
  readOperatorProof,
  storeOperatorSecret,
} from '@/lib/operator-proof'
import { rememberThisBrowser } from '@/lib/operator-remember'
import { Button } from '@/web/components/ui/button'
import { Input } from '@/web/components/ui/input'
import '@/web/styles/setup-proposal.css'

/** Where the console stands: whether this browser proved it is the operator. */
export function useUnlock() {
  const standing = useOperatorStanding()
  return { standing, state: unlockState(standing) }
}

/**
 * "Unlock approvals": the page's one bar. The way in is the single-use link
 * `agentos console --unlock` prints (redeemed on load); this form is the
 * alternative, pasting the operator secret. A secret goes into this tab's
 * session storage and the handshake of the next connection, only to the
 * console's own gateway. The gateway answers in its hello whether it accepted
 * it; this shows which of "accepted", "not accepted" and "an agent command is
 * running" it was.
 */
export function UnlockForm({ onDone }: { onDone?: () => void }) {
  const rpc = useRpc()
  const { state, standing } = useUnlock()
  const [value, setValue] = useState('')
  const id = useId()
  const hint = `${id}-hint`
  const title = `${id}-title`
  const held = readOperatorSecret() !== null || readOperatorProof() !== null

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    const secret = value.trim()
    if (!secret) return
    storeOperatorSecret(secret)
    setValue('')
    reauthenticate(rpc, operatorAuthFor(rpc.currentUrl))
    onDone?.()
  }

  const retry = () => reauthenticate(rpc, held ? operatorAuthFor(rpc.currentUrl) : null)
  const lock = () => {
    const proof = readOperatorProof()
    storeOperatorSecret(null)
    storeOperatorProof(null)
    // Revoke on the gateway too, then drop to an unproved connection.
    const revoked = proof ? rpc.call('operator.session.revoke', { proof }) : Promise.resolve()
    void revoked.catch(() => undefined).finally(() => reauthenticate(rpc, null))
  }

  // Unlocked with the pasted secret: trade it for a proof the gateway remembers, so the
  // next visit (and the next gateway start) needs no unlock.
  const pasted = state === 'proved' && readOperatorSecret() !== null && readOperatorProof() === null
  useEffect(() => {
    if (pasted) void rememberThisBrowser(rpc)
  }, [pasted, rpc])

  if (state === 'proved') {
    const remembered = readOperatorProof() !== null
    return (
      <section id="sp-unlock-bar" aria-labelledby={title} className="sp-unlock" data-state="proved">
        <p id={title} className="sp-unlock-line">
          <LockOpen aria-hidden className="size-4" />
          {remembered ? t('webSetup.rememberedTitle') : t('webSetup.unlockedTitle')}
        </p>
        {remembered ? (
          <p className="text-small text-text-muted">{t('webSetup.rememberedBody')}</p>
        ) : null}
        {held ? (
          <Button size="sm" variant="ghost" onClick={lock}>
            {remembered ? t('webSetup.forget') : t('webSetup.lock')}
          </Button>
        ) : null}
      </section>
    )
  }

  return (
    <form
      id="sp-unlock-bar"
      aria-labelledby={title}
      className="sp-unlock"
      data-state={state}
      onSubmit={submit}
    >
      <p id={title} className="sp-unlock-line">
        <Lock aria-hidden className="size-4" />
        {t('webSetup.unlockTitle')}
      </p>
      {standing.linkInvalid ? (
        <p role="alert" className="sp-unlock-error">
          <strong>{t('webSetup.unlockLinkInvalidTitle')}.</strong>{' '}
          {t('webSetup.unlockLinkInvalidBody')}
        </p>
      ) : null}
      {standing.linkUnusable ? (
        <p role="alert" className="sp-unlock-error">
          <strong>{t('webSetup.unlockLinkUnusableTitle')}.</strong>{' '}
          {t('webSetup.unlockLinkUnusableBody')}
        </p>
      ) : null}
      {state === 'rejected' ? (
        <p role="alert" className="sp-unlock-error">
          <strong>{t('webSetup.unlockRejectedTitle')}.</strong> {t('webSetup.unlockRejectedBody')}
        </p>
      ) : null}
      {state === 'busy' ? (
        <p role="status" className="sp-unlock-error">
          <strong>{t('webSetup.unlockBusyTitle')}.</strong> {t('webSetup.unlockBusyBody')}
        </p>
      ) : null}
      <p id={hint} className="text-small text-text-muted">
        {t('webSetup.unlockBody')} {t('webSetup.unlockWhere')}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor={id} className="sr-only">
          {t('webSetup.unlockField')}
        </label>
        <Input
          id={id}
          type="password"
          autoComplete="off"
          spellCheck={false}
          aria-describedby={hint}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          className="min-w-0 flex-1 font-mono"
        />
        <Button type="submit" variant="primary" disabled={!value.trim()}>
          {t('webSetup.unlockSubmit')}
        </Button>
        {state === 'busy' || (state === 'rejected' && held) ? (
          <Button type="button" variant="outline" onClick={retry}>
            {t('webSetup.unlockRetry')}
          </Button>
        ) : null}
      </div>
    </form>
  )
}

/**
 * The one unlock bar of the page (mounted by the shell while a request waits or
 * a page asks for it). Cards and forms point at it instead of each carrying
 * their own. Nothing renders once this browser is the operator, or before the
 * gateway has said what it is.
 */
export function UnlockBar() {
  const { state } = useUnlock()
  if (state === 'proved' || state === 'unknown') return null
  return (
    <div className="sp-unlock-bar">
      <UnlockForm />
    </div>
  )
}

/** Scroll to the page's unlock bar and focus its field. */
export function focusUnlockBar(): void {
  const bar = document.getElementById('sp-unlock-bar')
  bar?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  bar?.querySelector<HTMLInputElement>('input')?.focus({ preventScroll: true })
}
