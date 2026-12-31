/**
 * Connect with what this browser holds as the operator's proof at each handshake
 * (`operatorAuthFor`). Redeeming the nonce of an unlock link loads with
 * `operator-fragment.ts`, only when the address carries one.
 */
import { operatorAuthFor } from '@/lib/operator-proof'
import type { WsRpcClient } from '@/lib/ws-rpc'

/** `rpc.connect(url, token)` plus the proof this browser holds, if the URL may have it. */
export function connectWithOperatorProof(
  rpc: Pick<WsRpcClient, 'connect' | 'on' | 'call' | 'currentUrl'>,
  url: string,
  token: string | null | undefined,
  stillWanted: () => boolean = () => true,
): void {
  if (!location.hash.includes('unlock=')) {
    rpc.connect(url, token || undefined, operatorAuthFor)
    return
  }
  void import('@/lib/operator-fragment').then((m) => {
    if (stillWanted()) m.connectUnlocked(rpc, url, token)
  })
}
