import { useDeviceGate } from '@/lib/device-gate'
import type { WsRpcClient } from '@/lib/ws-rpc'

/**
 * Send a settings write that carries, or may carry, a secret: the value of a
 * variable, a provider key, a channel token.
 *
 * On a paired browser such a write is signed, and it is signed before it is
 * sent: sent bare first, to be told it needs a signature, the secret would
 * cross the wire twice and once outside the signed envelope. Any other
 * connection sends it as it always did.
 */
export function callWithSecret<T = unknown>(
  rpc: Pick<WsRpcClient, 'call' | 'callSigned'>,
  method: string,
  params: Record<string, unknown>,
): Promise<T> {
  return useDeviceGate.getState().via === 'device_session'
    ? rpc.callSigned<T>(method, params)
    : rpc.call<T>(method, params)
}
