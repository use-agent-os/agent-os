import { Lock } from 'lucide-react'
import { useId, useState, type FormEvent } from 'react'
import { toast } from 'sonner'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import { errorText } from '@/views/trading/logic'
import { Button } from '@/web/components/ui/button'
import { Input } from '@/web/components/ui/input'
import { isSignCancelled, useTradingWrite, useVaultWrite } from './writes'

// Unlocking and locking the vault from a paired browser. The password is
// typed here, leaves this component's state the moment it is sent, and
// travels beside the passkey's signature (`secrets`), never inside the text
// that is signed or shown. Locking is the safe direction and takes no
// signature.

export function UnlockForm() {
  const [password, setPassword] = useState('')
  const [problem, setProblem] = useState<string | null>(null)
  // Outside the mutation cache, which would keep the password after the answer.
  const vault = useVaultWrite()
  const id = useId()
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!password || vault.pending) return
    const secret = password
    // Not kept while the signing sheet is up: a dismissed sheet asks again.
    setPassword('')
    setProblem(null)
    vault
      .run('wallet.unlock', { password: secret })
      .then(() => toast.success(t('webTrading.unlocked')))
      .catch((err: unknown) => setProblem(isSignCancelled(err) ? null : errorText(err)))
  }
  return (
    <form
      onSubmit={submit}
      className="flex w-full max-w-xs flex-col gap-2 text-left"
      data-testid="trd-unlock"
    >
      <label htmlFor={id} className="text-small text-text-muted">
        {t('webTrading.vaultPassword')}
      </label>
      <Input
        id={id}
        type="password"
        autoComplete="current-password"
        value={password}
        aria-invalid={problem ? true : undefined}
        aria-describedby={problem ? `${id}-problem` : undefined}
        onChange={(e) => setPassword(e.target.value)}
      />
      {problem ? (
        <p id={`${id}-problem`} role="alert" className="text-small text-danger">
          {problem}
        </p>
      ) : null}
      <Button type="submit" variant="primary" disabled={!password || vault.pending}>
        {vault.pending ? t('webTrading.unlocking') : t('webTrading.unlock')}
      </Button>
    </form>
  )
}

export function LockButton() {
  const write = useTradingWrite()
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={write.isPending}
      onClick={() =>
        write.mutate({ method: 'wallet.lock', params: {}, done: t('webTrading.locked') })
      }
    >
      <Lock aria-hidden />
      {t('webTrading.lockVault')}
    </Button>
  )
}
