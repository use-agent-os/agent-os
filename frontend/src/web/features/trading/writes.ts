import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { useDeviceGate } from '@/lib/device-gate'
import type { WsRpcClient } from '@/lib/ws-rpc'
import { errorText } from '@/views/trading/logic'
import { TRADING_ROOT } from './data'

// What the Trading page may change, and from where. The page reads for
// anyone (`data.ts`); it writes only on a paired browser's connection
// (`device_session`), where the gateway holds each of these to that
// browser's passkey: an approval and an unlock come back
// `device.signature_required` and are signed in the sheet
// (`lib/passkey-request.ts`, which shows the terms first), and the safe
// direction (reject, lock) needs no signature. Every write goes through
// `write()`, which refuses a method off this list and any other connection.

export const TRADING_WRITE_METHODS = [
  'trading.bracket.approve',
  'trading.bracket.reject',
  'trading.dca.approve',
  'trading.dca.reject',
  'trading.orders.approve',
  'trading.orders.reject',
  'trading.trigger.approve',
  'trading.trigger.reject',
  'wallet.lock',
  'wallet.unlock',
] as const

export type TradingWriteMethod = (typeof TRADING_WRITE_METHODS)[number]

const WRITES: ReadonlySet<string> = new Set(TRADING_WRITE_METHODS)

type RpcLike = Pick<WsRpcClient, 'call' | 'waitForConnection'>

/** Whether this connection is a paired browser's: the only one the page writes on. */
export function canWrite(): boolean {
  return useDeviceGate.getState().via === 'device_session'
}

export function useCanWrite(): boolean {
  return useDeviceGate((s) => s.via === 'device_session')
}

export async function write<T>(
  rpc: RpcLike,
  method: TradingWriteMethod,
  params: Record<string, unknown> = {},
): Promise<T> {
  if (!WRITES.has(method)) throw new Error(`${method} is not a write this page sends`)
  if (!canWrite()) throw new Error(`${method} is sent only from a paired browser`)
  await rpc.waitForConnection()
  return rpc.call<T>(method, params)
}

/** The user closed the signing sheet: nothing was sent, and there is nothing to say. */
export function isSignCancelled(err: unknown): boolean {
  return (err as { name?: unknown } | null)?.name === 'SignCancelled'
}

/** What approves and rejects each thing that waits for the owner, and how it is named. */
export const DECISIONS = {
  order: { id: 'orderId', approve: 'trading.orders.approve', reject: 'trading.orders.reject' },
  dca: { id: 'mandateId', approve: 'trading.dca.approve', reject: 'trading.dca.reject' },
  trigger: {
    id: 'triggerId',
    approve: 'trading.trigger.approve',
    reject: 'trading.trigger.reject',
  },
  bracket: {
    id: 'bracketId',
    approve: 'trading.bracket.approve',
    reject: 'trading.bracket.reject',
  },
} as const satisfies Record<
  string,
  { id: string; approve: TradingWriteMethod; reject: TradingWriteMethod }
>

export type DecisionKind = keyof typeof DECISIONS

interface WriteRequest {
  method: TradingWriteMethod
  params: Record<string, unknown>
  /** Toasted when the gateway took it. */
  done?: string
  /** The caller shows a failure itself (a form with its own error line). */
  quiet?: boolean
}

/**
 * One write from the page. A cancelled signing sheet is silent; any other
 * failure is toasted unless the caller shows it. Whatever happened, what is
 * on screen is read again.
 */
export function useTradingWrite() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ method, params }: WriteRequest) => write(rpc, method, params),
    onSuccess: (_result, request) => {
      if (request.done) toast.success(request.done)
    },
    onError: (err, request) => {
      if (!request.quiet && !isSignCancelled(err)) toast.error(errorText(err))
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: [TRADING_ROOT] }),
  })
}
