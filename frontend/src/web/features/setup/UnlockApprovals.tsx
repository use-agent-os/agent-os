import { Lock, LockOpen } from 'lucide-react'
import { useId, useState } from 'react'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webSetup'
import { unlockState, useOperatorStanding } from '@/lib/operator-standing'
import { readOperatorSecret, storeOperatorSecret } from '@/lib/operator-proof'
import { Button } from '@/web/components/ui/button'
import { Input } from '@/web/components/ui/input'
import '@/web/styles/setup-proposal.css'

/** Where the console stands: whether this browser proved it is the operator. */
export function useUnlock() {
  const standing = useOperatorStanding()
  return { standing, state: unlockState(standing) }
}

/**
 * "Unlock approvals": paste the operator secret. It goes into this tab's
 * session storage and the handshake of the next connection, nowhere else.
 * The gateway answers in its hello whether it accepted it; this form shows
 * which of "accepted", "not accepted" and "an agent command is running" it was.
 */
export function UnlockForm({ onDone }: { onDone?: () => void }) {
  const rpc = useRpc()
  const { state } = useUnlock()
  const [value, setValue] = useState('')
  const id = useId()
  const hint = `${id}-hint`
  const held = readOperatorSecret() !== null

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    const secret = value.trim()
    if (!secret) return
    storeOperatorSecret(secret)
    setValue('')
    rpc.reauthenticate({ operatorSecret: secret })
    onDone?.()
  }

  const retry = () =>
    rpc.reauthenticate(held ? { operatorSecret: readOperatorSecret() ?? '' } : null)
  const lock = () => {
    storeOperatorSecret(null)
    rpc.reauthenticate(null)
  }

  if (state === 'proved') {
    return (
      <div className="sp-unlock" data-state="proved">
        <p className="sp-unlock-line">
          <LockOpen aria-hidden className="size-4" />
          {t('webSetup.unlockedTitle')}
        </p>
        {held ? (
          <Button size="sm" variant="ghost" onClick={lock}>
            {t('webSetup.lock')}
          </Button>
        ) : null}
      </div>
    )
  }

  return (
    <form className="sp-unlock" data-state={state} onSubmit={submit}>
      <p className="sp-unlock-line">
        <Lock aria-hidden className="size-4" />
        {t('webSetup.unlockTitle')}
      </p>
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
