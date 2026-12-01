/**
 * Connect with the operator's proof, when this tab holds one or the address
 * carries an unlock link. The initial bundle only checks whether there is
 * anything to do; the rules (where a proof may go, redeeming the link's nonce)
 * load with `operator-fragment.ts`, so a console that never unlocked approvals
 * does not carry them.
 */
import type { WsRpcClient } from '@/lib/ws-rpc'

function wantsProof(): boolean {
  try {
    return (
      location.hash.includes('unlock=') ||
      !!sessionStorage.getItem('agentos.operatorSecret') ||
      !!localStorage.getItem('agentos.operatorProof')
    )
  } catch {
    return false
  }
}

/** `rpc.connect(url, token)` plus the proof this tab holds, if the URL may have it. */
export function connectWithOperatorProof(
  rpc: Pick<WsRpcClient, 'connect' | 'on' | 'call' | 'currentUrl'>,
  url: string,
  token: string | null | undefined,
  stillWanted: () => boolean = () => true,
): void {
  if (!wantsProof()) {
    rpc.connect(url, token || undefined)
    return
  }
  void import('@/lib/operator-fragment').then((m) => {
    if (stillWanted()) m.connectUnlocked(rpc, url, token)
  })
}
