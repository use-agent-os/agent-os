import { useDeviceGate } from '@/lib/device-gate'
import type { WsRpcClient } from '@/lib/ws-rpc'

/**
 * Save one channel entry, which may hold the channel's token.
 *
 * A local or token connection asks the gateway to check the entry first
 * (`onboarding.channel.probe`) and then writes it. A paired browser sends the
 * entry once, signed, as the write alone: the gateway signs both for it, a
 * check of its own would be a second sheet for the same entry, and the write
 * runs the same check before it changes anything.
 */
export async function saveChannelEntry<T = unknown>(
  rpc: Pick<WsRpcClient, 'call' | 'callSigned'>,
  entry: Record<string, unknown>,
  expectedRevision: string | null | undefined,
): Promise<T> {
  const write = { entry, ...(expectedRevision ? { expectedRevision } : {}) }
  if (useDeviceGate.getState().via === 'device_session') {
    return rpc.callSigned<T>('onboarding.channel.upsert', write)
  }
  await rpc.call('onboarding.channel.probe', { entry })
  return rpc.call<T>('onboarding.channel.upsert', write)
}
