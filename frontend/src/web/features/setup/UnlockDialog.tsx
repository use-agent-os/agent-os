import { Check, Copy, Lock } from 'lucide-react'
import { useEffect, useId, useRef, useState } from 'react'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webSetup'
import { copyWithFallback } from '@/lib/clipboard'
import {
  operatorAuthFor,
  reauthenticate,
  readOperatorProof,
  readOperatorSecret,
  storeOperatorProof,
  storeOperatorSecret,
} from '@/lib/operator-proof'
import { useOperatorStanding } from '@/lib/operator-standing'
import { rememberOnceAccepted } from '@/lib/operator-remember'
import { Button } from '@/web/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/web/components/ui/dialog'
import { Input } from '@/web/components/ui/input'
import '@/web/styles/setup-proposal.css'
import { leaveUnlock, UNLOCK_COMMAND, useUnlock, useUnlockDialog } from './unlock'

function Command() {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  useEffect(() => {
    if (state === 'idle') return
    const timer = window.setTimeout(() => setState('idle'), 2500)
    return () => window.clearTimeout(timer)
  }, [state])
  return (
    <div className="sp-unlock-command">
      <code>{UNLOCK_COMMAND}</code>
      <span role="status" className="text-small text-text-muted">
        {state === 'failed' ? t('webSetup.unlockCopyFailed') : null}
        {state === 'copied' ? <span className="sr-only">{t('webSetup.unlockCopied')}</span> : null}
      </span>
      <Button
        size="icon-sm"
        variant="ghost"
        aria-label={t('webSetup.unlockCopy')}
        title={t('webSetup.unlockCopy')}
        onClick={() =>
          void copyWithFallback(UNLOCK_COMMAND).then(
            () => setState('copied'),
            () => setState('failed'),
          )
        }
      >
        {state === 'copied' ? <Check aria-hidden /> : <Copy aria-hidden />}
      </Button>
    </div>
  )
}

/** What the gateway said to the last try, or to the link. */
function Refusals() {
  const { state, standing } = useUnlock()
  const messages = [
    standing.linkInvalid && {
      title: t('webSetup.unlockLinkInvalidTitle'),
      body: t('webSetup.unlockLinkInvalidBody'),
    },
    standing.linkUnusable && {
      title: t('webSetup.unlockLinkUnusableTitle'),
      body: t('webSetup.unlockLinkUnusableBody'),
    },
    state === 'rejected' && {
      title: t('webSetup.unlockRejectedTitle'),
      body: t('webSetup.unlockRejectedBody'),
    },
  ].filter((message) => !!message)
  return (
    <>
      {messages.map(({ title, body }) => (
        <p key={title} role="alert" className="sp-unlock-error">
          <strong>{title}.</strong> {body}
        </p>
      ))}
      {state === 'busy' ? (
        <p role="status" className="sp-unlock-error">
          <strong>{t('webSetup.unlockBusyTitle')}.</strong> {t('webSetup.unlockBusyBody')}
        </p>
      ) : null}
    </>
  )
}

/**
 * "Unlock approvals": the console's one form for it. The way in is the single-use link
 * `agentos console --unlock` prints (redeemed when it is opened); pasting the operator
 * secret is the alternative. A secret goes into this tab's session storage and the
 * handshake of the next connection, only to the console's own gateway. The gateway answers
 * in its hello whether it accepted it; this shows which of "not accepted" and "an agent
 * command is running" it was, and closes by itself once the browser is proved.
 */
export function UnlockDialog() {
  const rpc = useRpc()
  const { state, standing } = useUnlock()
  const { open, asked } = useUnlockDialog()
  const [value, setValue] = useState('')
  const field = useRef<HTMLInputElement>(null)
  const id = useId()
  const where = `${id}-where`
  const held = readOperatorSecret() !== null || readOperatorProof() !== null
  const proved = state === 'proved' && standing !== asked.standing

  const close = () => {
    setValue('')
    useUnlockDialog.setState({ open: false })
  }
  useEffect(() => {
    if (proved && open) useUnlockDialog.setState({ open: false })
  }, [proved, open])

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    const secret = value.trim()
    if (!secret) return
    // The gateway just refused what this browser had remembered: it makes room for the new one.
    if (state === 'rejected' && standing.via === 'unbound') storeOperatorProof(null)
    storeOperatorSecret(secret)
    // What became of a link is over with this.
    useOperatorStanding.setState({ linkInvalid: false, linkUnusable: false })
    rememberOnceAccepted(rpc)
    setValue('')
    // Its button is off now: the next try starts in the field.
    field.current?.focus()
    reauthenticate(rpc, operatorAuthFor(rpc.currentUrl))
  }

  const retry = () => reauthenticate(rpc, held ? operatorAuthFor(rpc.currentUrl) : null)

  return (
    <Dialog open={open && !proved} onOpenChange={(next) => (next ? undefined : close())}>
      <DialogContent
        className="max-w-md"
        // The second click of a double click on what opened it lands beside it.
        onPointerDownOutside={(event) => event.preventDefault()}
        onOpenAutoFocus={(event) => {
          event.preventDefault()
          field.current?.focus()
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault()
          leaveUnlock(asked, proved)
        }}
      >
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Lock aria-hidden className="size-4 shrink-0" />
            {t('webSetup.unlockTitle')}
          </DialogTitle>
          <DialogDescription>{t('webSetup.unlockBody')}</DialogDescription>
        </DialogHeader>
        <Refusals />
        <section aria-labelledby={`${id}-link`} className="sp-unlock-step">
          <h3 id={`${id}-link`}>{t('webSetup.unlockLinkStep')}</h3>
          <p>{t('webSetup.unlockLinkBody')}</p>
          <Command />
        </section>
        <form className="sp-unlock-step" onSubmit={submit}>
          <h3>
            <label htmlFor={id}>{t('webSetup.unlockField')}</label>
          </h3>
          <p id={where}>
            {t('webSetup.unlockWhere')} <code>{t('webSetup.unlockFile')}</code>
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Input
              id={id}
              ref={field}
              type="password"
              autoComplete="off"
              spellCheck={false}
              aria-describedby={where}
              value={value}
              onChange={(e) => setValue(e.target.value)}
              className="min-w-0 flex-[1_1_10rem] font-mono"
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
      </DialogContent>
    </Dialog>
  )
}
