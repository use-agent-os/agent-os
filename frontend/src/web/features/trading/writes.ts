import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useCallback, useState } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { useDeviceGate } from '@/lib/device-gate'
import { SECRET_PARAM_NAMES } from '@/lib/sign-terms'
import type { WsRpcClient } from '@/lib/ws-rpc'
import { errorText } from '@/views/trading/logic'
import { TRADING_ROOT, TRADE_APPROVALS_KEY } from './data'

// What the Trading page may change, and from where. The page reads for
// anyone (`data.ts`); it writes only on a paired browser's connection
// (`device_session`), where the gateway holds each of these to that
// browser's passkey: an approval and an unlock are signed in the sheet
// (`lib/passkey-request.ts`, which shows the terms first) before anything
// is sent, and the safe direction (reject, lock) needs no signature. Every
// write goes through `write()`, which refuses a method off this list and
// any other connection.
//
// A paired browser's views also ask the engine things nobody else on the
// page asks: a live price for a swap or a bridge, a token by name, the pool a
// deposit would go into, what a wallet lets others spend. Those are not writes, but they make the gateway
// call a price source or read the chain for a wallet, so they keep to the
// same connection and go through `ask()`, behind a list of their own.

export const TRADING_WRITE_METHODS = [
  'trading.allowances.revoke',
  'trading.bracket.approve',
  'trading.bracket.create',
  'trading.bracket.fire',
  'trading.bracket.pause',
  'trading.bracket.reject',
  'trading.bracket.resume',
  'trading.bracket.stop',
  'trading.bridge.create',
  'trading.dca.approve',
  'trading.dca.create',
  'trading.dca.pause',
  'trading.dca.reject',
  'trading.dca.resume',
  'trading.dca.run',
  'trading.dca.stop',
  'trading.dca.update',
  'trading.lp.add',
  'trading.lp.collect',
  'trading.lp.remove',
  'trading.orders.approve',
  'trading.orders.reject',
  'trading.send',
  'trading.swap',
  'trading.tokens.hide',
  'trading.trigger.approve',
  'trading.trigger.create',
  'trading.trigger.fire',
  'trading.trigger.pause',
  'trading.trigger.reject',
  'trading.trigger.resume',
  'trading.trigger.stop',
  'wallet.changePassword',
  'wallet.create',
  'wallet.createBatch',
  'wallet.export',
  'wallet.exportBatch',
  'wallet.import',
  'wallet.importBatch',
  'wallet.lock',
  'wallet.remove',
  'wallet.removeBatch',
  'wallet.rename',
  'wallet.setPrimary',
  'wallet.setUnlockMode',
  'wallet.setup',
  'wallet.unlock',
] as const

export type TradingWriteMethod = (typeof TRADING_WRITE_METHODS)[number]

const WRITES: ReadonlySet<string> = new Set(TRADING_WRITE_METHODS)

/** What a paired browser's views ask beyond the page's reads. Nothing here moves money. */
export const TRADING_TICKET_METHODS = [
  'trading.allowances.list',
  'trading.bridge.quote',
  'trading.lp.pool',
  'trading.quote',
  'trading.tokens.search',
] as const

export type TradingTicketMethod = (typeof TRADING_TICKET_METHODS)[number]

const ASKS: ReadonlySet<string> = new Set(TRADING_TICKET_METHODS)

/**
 * The writes the gateway takes on the session alone: the safe direction.
 * Every other write is signed before it is sent, so it leaves this browser
 * once, as its signed form: a vault password never goes out bare to be
 * refused and sent again. Held to the gateway's own table by
 * `tests/test_console_trading_writes.py`.
 */
export const TRADING_UNSIGNED_WRITES = [
  'trading.bracket.pause',
  'trading.bracket.reject',
  'trading.bracket.stop',
  'trading.dca.pause',
  'trading.dca.reject',
  'trading.dca.stop',
  'trading.orders.reject',
  'trading.trigger.pause',
  'trading.trigger.reject',
  'trading.trigger.stop',
  'wallet.lock',
] as const satisfies readonly TradingWriteMethod[]

const UNSIGNED: ReadonlySet<string> = new Set(TRADING_UNSIGNED_WRITES)

type RpcLike = Pick<WsRpcClient, 'call' | 'callSigned' | 'waitForConnection'>

/** Whether this connection is a paired browser's: the only one the page writes on. */
export function canWrite(): boolean {
  return useDeviceGate.getState().via === 'device_session'
}

export function useCanWrite(): boolean {
  return useDeviceGate((s) => s.via === 'device_session')
}

async function send<T>(
  rpc: RpcLike,
  listed: ReadonlySet<string>,
  method: string,
  params: Record<string, unknown>,
): Promise<T> {
  if (!listed.has(method)) throw new Error(`${method} is not a write or a question this page sends`)
  if (!canWrite()) throw new Error(`${method} is sent only from a paired browser`)
  await rpc.waitForConnection()
  if (listed === WRITES && !UNSIGNED.has(method)) return rpc.callSigned<T>(method, params)
  // Nothing that must be signed rides on a request that is not.
  for (const name of SECRET_PARAM_NAMES) {
    if (Object.hasOwn(params, name)) throw new Error(`${method} does not carry ${name}`)
  }
  return rpc.call<T>(method, params)
}

export function write<T>(
  rpc: RpcLike,
  method: TradingWriteMethod,
  params: Record<string, unknown> = {},
): Promise<T> {
  return send<T>(rpc, WRITES, method, params)
}

/** A question to the engine from a paired browser's view: a price, a token, the allowances. */
export function ask<T>(
  rpc: RpcLike,
  method: TradingTicketMethod,
  params: Record<string, unknown> = {},
): Promise<T> {
  return send<T>(rpc, ASKS, method, params)
}

/** The user closed the signing sheet: nothing was sent, and there is nothing to say. */
export function isSignCancelled(err: unknown): boolean {
  return (err as { name?: unknown } | null)?.name === 'SignCancelled'
}

/**
 * What approves and rejects each thing that waits for the owner, and how it is
 * named. Held to the engine's own kinds by
 * `tests/test_gateway/test_rpc_trading_approvals.py`.
 */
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
    mutationFn: ({ method, params }: WriteRequest) => write<unknown>(rpc, method, params),
    onSuccess: (_result, request) => {
      if (request.done) toast.success(request.done)
    },
    onError: (err, request) => {
      if (!request.quiet && !isSignCancelled(err)) toast.error(errorText(err))
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: [TRADING_ROOT] })
      void queryClient.invalidateQueries({ queryKey: TRADE_APPROVALS_KEY })
    },
  })
}

/**
 * A vault write: one whose request or answer may hold a password or a key.
 * It is sent outside the mutation cache, which would keep both for minutes
 * after the answer; the caller holds the answer only as long as it shows it.
 * Whatever happened, what is on screen is read again.
 */
export function useVaultWrite() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const [pending, setPending] = useState(false)
  const run = useCallback(
    async <T>(method: TradingWriteMethod, params: Record<string, unknown> = {}): Promise<T> => {
      setPending(true)
      try {
        return await write<T>(rpc, method, params)
      } finally {
        setPending(false)
        void queryClient.invalidateQueries({ queryKey: [TRADING_ROOT] })
      }
    },
    [rpc, queryClient],
  )
  return { run, pending }
}
