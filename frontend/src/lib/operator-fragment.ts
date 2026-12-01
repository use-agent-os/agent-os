/**
 * The link `agentos console --unlock` prints carries a single-use nonce in its
 * fragment (`#unlock=<nonce>`), never the operator secret. A fragment is not
 * sent in an HTTP request, but the browser's history keeps the address: the
 * nonce is dead once redeemed or after two minutes, so that entry is harmless.
 * This is loaded only when the address has one.
 */
import {
  noteOperatorGranted,
  noteOperatorHello,
  useOperatorStanding,
} from '@/lib/operator-standing'
import { operatorAuthFor, proofAllowedFor, storeOperatorProof } from '@/lib/operator-proof'
import { browserLabel } from '@/lib/operator-remember'
import type { WsRpcClient } from '@/lib/ws-rpc'

const FRAGMENT = 'unlock'

/** Take `#unlock=<nonce>` from the address bar and remove it from the URL. */
export function takeUnlockNonce(): string | null {
  const raw = (location.hash ?? '').replace(/^#/, '')
  if (!raw.includes(`${FRAGMENT}=`)) return null
  const params = new URLSearchParams(raw)
  const nonce = params.get(FRAGMENT)?.trim() || null
  params.delete(FRAGMENT)
  const rest = params.toString()
  history.replaceState(
    history.state,
    '',
    `${location.pathname}${location.search}${rest ? `#${rest}` : ''}`,
  )
  return nonce
}

/**
 * Spend the nonce on this connection: the gateway makes it the operator's and
 * returns the session proof this browser remembers for every later connect.
 * Never sent to a gateway other than the console's own.
 */
export async function redeemUnlockNonce(
  rpc: Pick<WsRpcClient, 'call' | 'currentUrl'>,
  nonce: string,
  hello?: unknown,
): Promise<boolean> {
  // Record the hello first so the grant below is tied to this connection's hello.
  if (hello !== undefined) noteOperatorHello(hello)
  if (!proofAllowedFor(rpc.currentUrl, location)) {
    // The link was taken from the address, so say why it does nothing here.
    useOperatorStanding.setState({ linkUnusable: true })
    return false
  }
  try {
    const res = await rpc.call<{ proof?: string }>('operator.unlock.redeem', {
      nonce,
      label: browserLabel(),
    })
    if (typeof res?.proof === 'string' && res.proof) storeOperatorProof(res.proof)
    noteOperatorGranted()
    return true
  } catch {
    useOperatorStanding.setState({ linkInvalid: true })
    return false
  }
}

/**
 * Connect carrying what this tab holds. A link's nonce is taken from the
 * address first and redeemed after the first hello, never in the handshake.
 */
export function connectUnlocked(
  rpc: Pick<WsRpcClient, 'connect' | 'on' | 'call' | 'currentUrl'>,
  url: string,
  token: string | null | undefined,
): void {
  const nonce = takeUnlockNonce()
  if (nonce) {
    const off = rpc.on('_hello', (hello) => {
      // Only the hello of the connection this call opened: a stale socket's
      // late hello (a reconnect race) must not spend the nonce on it.
      if (rpc.currentUrl !== url) return
      off()
      void redeemUnlockNonce(rpc, nonce, hello)
    })
  }
  const proof = operatorAuthFor(url)
  if (proof) rpc.connect(url, token || undefined, proof)
  else rpc.connect(url, token || undefined)
}
