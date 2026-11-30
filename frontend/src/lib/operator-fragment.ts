/**
 * The link `agentos console --unlock` prints carries the operator secret in its
 * fragment (`#unlock=<secret>`). A fragment is never sent in an HTTP request.
 * This is loaded only when the address has one; the secret
 * is kept the way a pasted one is (`operator-proof.ts`).
 */
import { storeOperatorSecret } from '@/lib/operator-proof'

const FRAGMENT = 'unlock'

/**
 * Take `#unlock=<secret>` from the address bar: keep it for this tab and
 * remove it from the URL (and the history entry). Call before the first connect.
 */
export function takeUnlockFragment(): void {
  const raw = (location.hash ?? '').replace(/^#/, '')
  if (!raw.includes(`${FRAGMENT}=`)) return
  const params = new URLSearchParams(raw)
  const secret = params.get(FRAGMENT)
  if (secret) storeOperatorSecret(secret.trim())
  params.delete(FRAGMENT)
  const rest = params.toString()
  history.replaceState(
    history.state,
    '',
    `${location.pathname}${location.search}${rest ? `#${rest}` : ''}`,
  )
}
