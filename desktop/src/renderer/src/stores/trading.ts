import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useCallback } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import {
  gatedCall,
  installTradingWriteGate,
  invalidateTrading,
  primeTradingList,
  TRADING_KEYS,
  type RpcCall,
  type TradingWrite,
  type WriteContext,
} from '@/views/trading/store'
import { t, type MessageKey } from '~/i18n'
import { isTouchIdDeclined, requireBiometric, type GateKind } from '~/lib/biometric-gate'
import { signRequestParams, signsRequest } from '~/lib/signed-request'
import { errorText } from '~/views/trading/logic'
import { answeredBracketFire } from '~/views/trading/desk/bracket-logic'
import { answeredFire } from '~/views/trading/desk/trigger-logic'
import {
  bracketAskById,
  bracketTouchId,
  mandateAskById,
  mandateTouchId,
  manualTradeTouchId,
  orderTouchId,
  triggerAskById,
  triggerTouchId,
  vaultReason,
  type BracketTouchOp,
  type MandateTouchOp,
  type TriggerTouchOp,
} from '~/views/trading/touch-id'
import type {
  Bracket,
  BracketLeg,
  BracketPayload,
  Mandate,
  MandatePayload,
  Trigger,
  TriggerPayload,
} from '~/views/trading/types'

/**
 * The desktop's half of the trading store. What every console shares (the
 * read hooks, the mutations, the list of writes) lives in the web source,
 * `frontend/src/views/trading/store.ts`, and is re-exported here so the
 * desktop's imports do not change. This file adds what only the desktop has:
 * Touch ID in front of the writes, and the desk's action hooks with their
 * toasts.
 */
export * from '@/views/trading/store'

/* ── Touch ID: the one door in front of every money-moving write ───────── */

interface WriteAsk {
  kind: GateKind
  reason: string
  /** What is asking, for `useTouchIdPrompt`. */
  key: string | null
}

/**
 * How one write is asked for. null: the write is never gated; a gate that
 * resolves null: these params move nothing (a DCA rename).
 */
type WriteGate =
  | ((
      params: Record<string, unknown>,
      ctx: WriteContext,
      call: RpcCall,
    ) => Promise<WriteAsk | null>)
  | null

const idOf = (params: Record<string, unknown>, field: string): string =>
  typeof params[field] === 'string' ? (params[field] as string) : ''

function mandateGate(op: Exclude<MandateTouchOp, 'create'>): NonNullable<WriteGate> {
  return async (params, ctx, call) => {
    const id = idOf(params, 'mandateId')
    const ask =
      ctx.mandate && ctx.mandate.id === id
        ? mandateTouchId(op === 'update' ? patchedMandate(ctx.mandate, params) : ctx.mandate, op)
        : await mandateAskById(call, id, op)
    return { ...ask, key: `mandate:${id}` }
  }
}

function triggerGate(op: TriggerTouchOp): WriteGate {
  return async (params, ctx, call) => {
    const id = idOf(params, 'triggerId')
    const ask =
      ctx.trigger && ctx.trigger.id === id
        ? triggerTouchId(ctx.trigger, op)
        : await triggerAskById(call, id, op)
    return { ...ask, key: `trigger:${id}` }
  }
}

function bracketGate(op: BracketTouchOp): WriteGate {
  return async (params, ctx, call) => {
    const id = idOf(params, 'bracketId')
    const ask =
      ctx.bracket && ctx.bracket.id === id
        ? bracketTouchId(ctx.bracket, op)
        : await bracketAskById(call, id, op)
    return { ...ask, key: `bracket:${id}` }
  }
}

function manualGate(op: 'swap' | 'send' | 'bridge'): WriteGate {
  return async (params, ctx) => ({
    ...manualTradeTouchId(op, {
      what: ctx.what ?? '',
      chainId: typeof params.chainId === 'number' ? params.chainId : 0,
      valueUsd: ctx.valueUsd,
    }),
    key: `trade:${op}`,
  })
}

function vaultGate(action: 'export' | 'remove'): WriteGate {
  return async (params, ctx) => {
    const address = idOf(params, 'address')
    const which =
      action === 'remove' ? 'remove' : params.format === 'privateKey' ? 'export' : 'exportKeystore'
    return {
      kind: 'vault',
      reason: vaultReason(which, { address, label: ctx.label }),
      key: `wallet:${address.toLowerCase()}`,
    }
  }
}

/** `trading.dca.update` params read as the mandate they would leave behind. */
function patchedMandate(m: Mandate, patch: Record<string, unknown>): Mandate {
  const num = (k: string): number | undefined =>
    typeof patch[k] === 'number' ? (patch[k] as number) : undefined
  const runsMax = num('runsMax')
  return {
    ...m,
    name: typeof patch.name === 'string' && patch.name ? patch.name : m.name,
    budget: {
      ...m.budget,
      usdPerRun: num('usdPerRun') ?? m.budget?.usdPerRun,
      capUsd: num('capUsd') ?? m.budget?.capUsd,
    },
    runs: { ...m.runs, max: runsMax === undefined ? m.runs?.max : runsMax || null },
  }
}

/** An operator's own `trading.dca.create`: the mandate is active at once. */
const createMandateGate: WriteGate = async (params) => {
  const num = (k: string): number | undefined =>
    typeof params[k] === 'number' ? (params[k] as number) : undefined
  const chainId = num('chainId') ?? 0
  const draft = {
    name: typeof params.name === 'string' ? params.name : '',
    chain: { id: chainId, name: '' },
    budget: { usdPerRun: num('usdPerRun'), capUsd: num('capUsd') },
    runs: { max: num('runsMax') ?? null },
  } as unknown as Mandate
  return { ...mandateTouchId(draft, 'create'), key: 'mandate:new' }
}

/** A `trading.dca.update` that renames only moves nothing; anything else may spend more. */
const updateMandateGate: WriteGate = async (params, ctx, call) => {
  const changes = Object.keys(params).filter((k) => k !== 'mandateId' && k !== 'name')
  return changes.length ? mandateGate('update')(params, ctx, call) : null
}

/** A write nobody classified: asked for as high-risk, naming the method. */
const unknownWriteGate =
  (method: string): NonNullable<WriteGate> =>
  async () => ({
    kind: 'approve-high',
    reason: t('trading.touchId.reason.write').replace('{method}', method),
    key: null,
  })

/**
 * Every trading/wallet write the renderer sends, and how Touch ID stands in
 * front of it (Settings › Security). A gated write is one that places,
 * fills or fires a trade, or grants (or re-grants) a standing permission to
 * spend: approvals, "Fire now" / "Buy now" / "Sell now", resumes, a swap or
 * send typed at the desk, an operator's own DCA, and a key export or a
 * wallet removal. Nothing else is: a reject, pause or stop only takes
 * permission away; an LP collect/remove parks an order that is approved
 * (and gated) on its own card.
 *
 * `gatedCall` is the only way the store sends a write, and a method missing
 * from this table is asked for as high-risk: a new write cannot skip the
 * gate by being forgotten here (`stores/trading.test.ts` checks every write
 * in `DESKTOP_REQUIRED_METHODS` is classified).
 */
const WRITE_GATES: Readonly<Record<TradingWrite, WriteGate>> = {
  'trading.orders.approve': async (params, ctx) => {
    const orderId = idOf(params, 'orderId')
    const ask = ctx.order
      ? orderTouchId(ctx.order, ctx.legs?.length ? ctx.legs : undefined)
      : {
          kind: 'approve-high' as const,
          reason: t('trading.touchId.reason.orderId').replace('{id}', orderId),
        }
    return { ...ask, key: orderId }
  },
  'trading.orders.reject': null,
  'trading.swap': manualGate('swap'),
  'trading.send': manualGate('send'),
  'trading.bridge.create': manualGate('bridge'),
  'trading.allowances.revoke': null,
  'trading.unwrap': null,
  'trading.sync': null,
  'trading.tokens.hide': null,
  'trading.probe': null,
  'trading.lp.add': unknownWriteGate('trading.lp.add'),
  'trading.lp.collect': null,
  'trading.lp.remove': null,
  'trading.dca.create': createMandateGate,
  'trading.dca.update': updateMandateGate,
  'trading.dca.approve': mandateGate('approve'),
  'trading.dca.run': mandateGate('run'),
  'trading.dca.resume': mandateGate('resume'),
  'trading.dca.reject': null,
  'trading.dca.pause': null,
  'trading.dca.stop': null,
  // The desk has no form for these two (an agent sets them up and the owner
  // approves); the web console of a paired browser does. Asked for as
  // high-risk should the desk ever send one.
  'trading.trigger.create': unknownWriteGate('trading.trigger.create'),
  'trading.trigger.approve': triggerGate('approve'),
  'trading.trigger.fire': triggerGate('fire'),
  'trading.trigger.resume': triggerGate('resume'),
  'trading.trigger.reject': null,
  'trading.trigger.pause': null,
  'trading.trigger.stop': null,
  'trading.bracket.create': unknownWriteGate('trading.bracket.create'),
  'trading.bracket.approve': bracketGate('approve'),
  'trading.bracket.fire': bracketGate('fire'),
  'trading.bracket.resume': bracketGate('resume'),
  'trading.bracket.reject': null,
  'trading.bracket.pause': null,
  'trading.bracket.stop': null,
  'wallet.changePassword': unknownWriteGate('wallet.changePassword'),
  'wallet.export': vaultGate('export'),
  'wallet.remove': vaultGate('remove'),
  'wallet.removeBatch': async (params) => {
    const n = Array.isArray(params.addresses) ? params.addresses.length : 0
    return {
      kind: 'vault',
      reason: t('trading.touchId.reason.removeBatch').replace('{n}', String(n)),
      key: 'wallet:remove-batch',
    }
  },
  'wallet.create': null,
  'wallet.createBatch': null,
  // The keys and phrases of the wallets just made. With the vault password it
  // is an export like any other; `touchId: true` means the sheet has just had
  // the operator confirm with Touch ID itself (whatever Settings › Security
  // says), so it is not asked twice.
  'wallet.exportBatch': async (params) =>
    params.touchId === true
      ? null
      : { kind: 'vault', reason: t('trading.touchId.reason.exportBatch'), key: 'wallet:batch' },
  'wallet.import': null,
  'wallet.importBatch': null,
  'wallet.lock': null,
  'wallet.rename': null,
  'wallet.setPrimary': null,
  'wallet.setUnlockMode': null,
  'wallet.setup': null,
  'wallet.unlock': null,
}

/**
 * The table by method name. Its keys are the shared store's `TRADING_WRITES`
 * exactly, so a write added there does not compile here until it says how
 * Touch ID stands in front of it.
 */
export const TRADING_WRITE_GATES: Readonly<Record<string, WriteGate>> = WRITE_GATES

/**
 * Touch ID for one write, when Settings › Security asks for it. Resolves
 * when the write may go; throws `TouchIdDeclined` (already toasted) when it
 * may not, with nothing sent.
 */
export async function requireWriteTouchId(
  call: RpcCall,
  method: string,
  params: Record<string, unknown>,
  ctx: WriteContext = {},
): Promise<void> {
  const gate = Object.hasOwn(TRADING_WRITE_GATES, method)
    ? TRADING_WRITE_GATES[method]
    : unknownWriteGate(method)
  if (!gate) return
  const ask = await gate(params, ctx, call)
  if (ask) await requireBiometric(ask.kind, ask.reason, ask.key)
}

/**
 * The desktop's gate, installed in the shared store: the Touch ID prompt
 * first, the RPC only once it passed. Every write the store sends, shared
 * half and this one, comes through here.
 *
 * On a paired connection to a gateway elsewhere, the writes that gateway
 * wants signed go to main instead (`lib/signed-request.ts`): its Touch ID
 * sheet, worded from the request itself, is the prompt, whatever Settings ›
 * Security says, and this gate's own is skipped so nobody is asked twice.
 */
installTradingWriteGate(async (call, method, params, ctx) => {
  if (signsRequest(method)) {
    const signed = await signRequestParams(call, method, params, [
      ctx.approval,
      ctx.order?.approval,
      ctx.mandate?.approval,
      ctx.trigger?.approval,
      ctx.bracket?.approval,
    ])
    return call(method, signed)
  }
  await requireWriteTouchId(call, method, params, ctx)
  return call(method, params)
})

/* ── DCA mandates (docs/dca.md) ──────────────────────────────────────────── */

export type MandateAction = 'approve' | 'reject' | 'pause' | 'resume' | 'stop' | 'run'

/** Operator writes on one mandate. Every answer is the full, refreshed card payload. */
export interface MandateActions {
  /** Resolves null when the engine refused (already toasted). */
  create: (params: Record<string, unknown>) => Promise<MandatePayload | null>
  update: (mandate: Mandate, patch: Record<string, unknown>) => Promise<MandatePayload | null>
  /** Asks for Touch ID first when Settings › Security says so; null when declined. */
  approve: (mandate: Mandate) => Promise<MandatePayload | null>
  reject: (mandate: Mandate, reason?: string) => Promise<MandatePayload | null>
  pause: (mandate: Mandate) => Promise<MandatePayload | null>
  resume: (mandate: Mandate) => Promise<MandatePayload | null>
  stop: (mandate: Mandate, reason?: string) => Promise<MandatePayload | null>
  /** "Buy now": one run at once; the payload carries `run`. */
  run: (mandate: Mandate) => Promise<MandatePayload | null>
  /** The mandate with a write in flight, or null. */
  pending: string | null
  busy: boolean
}

const DONE_KEYS: Record<MandateAction, MessageKey> = {
  approve: 'trading.dca.toast.approved',
  reject: 'trading.dca.toast.rejected',
  pause: 'trading.dca.toast.paused',
  resume: 'trading.dca.toast.resumed',
  stop: 'trading.dca.toast.stopped',
  run: 'trading.dca.toast.ran',
}

/**
 * The "Buy now" answer, said as what happened to the buy: bought, placed,
 * waiting for approval, skipped (and why), failed (and why). A skip is not a
 * success — it used to toast the same green check as a buy, and read as
 * nothing having happened at all. An answer without `run` falls back to the
 * newest manual run in the mandate's history, and says so when there is none.
 */
export function runToast(res: MandatePayload | null | undefined, mandate: Mandate): void {
  const name = res?.mandate?.name || mandate.name
  const id = `dca-${mandate.id}`
  const newest = res?.mandate?.history?.[0]
  const run = res?.run ?? (newest?.manual ? newest : undefined)
  const why = (key: MessageKey) => `${t(key)}${run?.reason ? `: ${run.reason}` : ''} · ${name}`
  switch (run?.status) {
    case 'filled':
      toast.success(`${t('trading.dca.toast.filled')} · ${name}`, { id })
      return
    case 'pending':
      toast.success(`${t('trading.dca.toast.ran')} · ${name}`, { id })
      return
    case 'parked':
      toast.info(`${t('trading.dca.toast.parked')} · ${name}`, { id })
      return
    case 'skipped':
      toast.warning(why('trading.dca.toast.runSkipped'), { id })
      return
    case 'failed':
      toast.error(why('trading.dca.toast.runFailed'), { id })
      return
    case 'expired':
    case 'rejected':
      toast.warning(why('trading.dca.toast.runVoid'), { id })
      return
    default:
      toast.info(`${t('trading.dca.toast.noRun')} · ${name}`, { id })
  }
}

/**
 * An approve carries the digest of the proposal as it was shown, so one that
 * changed since is refused by the engine (`trading.approval_changed`).
 */
function approvalEcho(
  action: string,
  shown: { approval?: { digest: string } | null },
): { approvalDigest?: string } {
  const digest = action === 'approve' ? shown.approval?.digest : undefined
  return digest ? { approvalDigest: digest } : {}
}

/**
 * The mandate controls the desk offers (the Missions rows, the approval
 * card, the DCA contract). Each write toasts its own outcome, keyed by the
 * mandate so a second click replaces the first toast instead of stacking.
 */
export function useMandateActions(): MandateActions {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const mutation = useMutation({
    mutationFn: ({
      method,
      params,
      ctx,
    }: {
      method: string
      params: Record<string, unknown>
      id: string | null
      ctx?: WriteContext
    }) => gatedCall<MandatePayload>((m, p) => rpc.call(m, p), method, params, ctx),
    onSettled: () => invalidateTrading(queryClient),
  })
  const { mutateAsync } = mutation
  const write = useCallback(
    async (
      method: string,
      params: Record<string, unknown>,
      id: string | null,
      done: (res: MandatePayload) => void,
      ctx?: WriteContext,
    ): Promise<MandatePayload | null> => {
      try {
        const res = await mutateAsync({ method, params, id, ctx })
        done(res)
        return res ?? null
      } catch (err) {
        // Touch ID said no: the gate has toasted why, and nothing was sent.
        if (isTouchIdDeclined(err)) return null
        toast.error(`${t('trading.dca.toast.failed')}: ${errorText(err)}`, {
          id: `dca-${id ?? 'new'}`,
        })
        return null
      }
    },
    [mutateAsync],
  )
  const act = useCallback(
    (action: MandateAction, mandate: Mandate, extra: Record<string, unknown> = {}) =>
      write(
        `trading.dca.${action}`,
        { mandateId: mandate.id, ...approvalEcho(action, mandate), ...extra },
        mandate.id,
        (res) => {
          const name = res?.mandate?.name || mandate.name
          if (action === 'run') {
            runToast(res, mandate)
            return
          }
          toast.success(`${t(DONE_KEYS[action])} · ${name}`, { id: `dca-${mandate.id}` })
        },
        { mandate },
      ),
    [write],
  )
  const pending = mutation.isPending ? (mutation.variables?.id ?? null) : null
  return {
    create: (params) =>
      write('trading.dca.create', params, null, (res) =>
        toast.success(
          `${
            res?.mandate?.status === 'awaiting_approval'
              ? t('trading.dca.toast.proposed')
              : t('trading.dca.toast.created')
          } · ${res?.mandate?.name ?? String(params.name ?? '')}`,
          { id: 'dca-new' },
        ),
      ),
    update: (mandate, patch) =>
      write(
        'trading.dca.update',
        { mandateId: mandate.id, ...patch },
        mandate.id,
        (res) =>
          toast.success(
            `${t('trading.dca.toast.updated')} · ${res?.mandate?.name ?? mandate.name}`,
            { id: `dca-${mandate.id}` },
          ),
        { mandate },
      ),
    // A mandate is a standing permission to spend, and Buy now spends at
    // once: every write goes through `gatedCall` (TRADING_WRITE_GATES), so
    // with Touch ID on the fingerprint comes first and a declined prompt
    // (already toasted) sends nothing and resolves null.
    approve: (mandate) => act('approve', mandate),
    reject: (mandate, reason) => act('reject', mandate, reason ? { reason } : {}),
    pause: (mandate) => act('pause', mandate),
    resume: (mandate) => act('resume', mandate),
    stop: (mandate, reason) => act('stop', mandate, reason ? { reason } : {}),
    run: (mandate) => act('run', mandate),
    pending,
    busy: mutation.isPending,
  }
}

/* ── Price triggers (docs/triggers.md) ───────────────────────────────────── */

export type TriggerAction = 'approve' | 'reject' | 'pause' | 'resume' | 'stop' | 'fire'

/** Operator writes on one trigger. Every answer is the full, refreshed card payload. */
export interface TriggerActions {
  /** Asks for Touch ID first when Settings › Security says so; null when declined. */
  approve: (trigger: Trigger) => Promise<TriggerPayload | null>
  reject: (trigger: Trigger, reason?: string) => Promise<TriggerPayload | null>
  pause: (trigger: Trigger) => Promise<TriggerPayload | null>
  resume: (trigger: Trigger) => Promise<TriggerPayload | null>
  stop: (trigger: Trigger, reason?: string) => Promise<TriggerPayload | null>
  /** "Fire now": one fire at once, whatever the condition; the payload carries `fire`. */
  fire: (trigger: Trigger) => Promise<TriggerPayload | null>
  /** The trigger with a write in flight, or null. */
  pending: string | null
  busy: boolean
}

const TRIGGER_DONE_KEYS: Record<Exclude<TriggerAction, 'fire'>, MessageKey> = {
  approve: 'trading.trigger.toast.approved',
  reject: 'trading.trigger.toast.rejected',
  pause: 'trading.trigger.toast.paused',
  resume: 'trading.trigger.toast.resumed',
  stop: 'trading.trigger.toast.stopped',
}

/**
 * The "Fire now" answer, said as what the fire did: alerted, placed, filled,
 * waiting for approval, skipped (and why), failed (and why). A skip is not a
 * success and never toasts a green check.
 */
export function fireToast(res: TriggerPayload | null | undefined, trigger: Trigger): void {
  const name = res?.trigger?.name || trigger.name
  const id = `trigger-${trigger.id}`
  const fire = answeredFire(res?.fire, res?.trigger)
  const why = (key: MessageKey) => `${t(key)}${fire?.reason ? `: ${fire.reason}` : ''} · ${name}`
  switch (fire?.status) {
    case 'alerted':
      toast.success(`${t('trading.trigger.toast.alerted')} · ${name}`, { id })
      return
    case 'filled':
      toast.success(`${t('trading.trigger.toast.filled')} · ${name}`, { id })
      return
    case 'pending':
      toast.success(`${t('trading.trigger.toast.placed')} · ${name}`, { id })
      return
    case 'parked':
      toast.info(`${t('trading.trigger.toast.parked')} · ${name}`, { id })
      return
    case 'skipped':
      toast.warning(why('trading.trigger.toast.skipped'), { id })
      return
    case 'failed':
      toast.error(why('trading.trigger.toast.fireFailed'), { id })
      return
    case 'expired':
    case 'rejected':
      toast.warning(why('trading.trigger.toast.void'), { id })
      return
    default:
      toast.info(`${t('trading.trigger.toast.noFire')} · ${name}`, { id })
  }
}

/**
 * The trigger controls the desk offers (the Missions rows, the approval
 * card). Each write toasts its own outcome, keyed by the trigger so a second
 * click replaces the first toast instead of stacking.
 */
export function useTriggerActions(): TriggerActions {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const mutation = useMutation({
    mutationFn: ({
      method,
      params,
      ctx,
    }: {
      method: string
      params: Record<string, unknown>
      id: string
      ctx?: WriteContext
    }) => gatedCall<TriggerPayload>((m, p) => rpc.call(m, p), method, params, ctx),
    // The answer is the refreshed trigger: the Missions row shows it at once,
    // then the sweep re-reads everything it moved.
    onSuccess: (res) =>
      primeTradingList(queryClient, TRADING_KEYS.trigger, 'triggers', res?.trigger),
    onSettled: () => invalidateTrading(queryClient),
  })
  const { mutateAsync } = mutation
  const act = useCallback(
    async (
      action: TriggerAction,
      trigger: Trigger,
      extra: Record<string, unknown> = {},
    ): Promise<TriggerPayload | null> => {
      try {
        const res = await mutateAsync({
          method: `trading.trigger.${action}`,
          params: { triggerId: trigger.id, ...approvalEcho(action, trigger), ...extra },
          id: trigger.id,
          ctx: { trigger },
        })
        if (action === 'fire') fireToast(res, trigger)
        else
          toast.success(`${t(TRIGGER_DONE_KEYS[action])} · ${res?.trigger?.name || trigger.name}`, {
            id: `trigger-${trigger.id}`,
          })
        return res ?? null
      } catch (err) {
        if (isTouchIdDeclined(err)) return null
        toast.error(`${t('trading.trigger.toast.failed')}: ${errorText(err)}`, {
          id: `trigger-${trigger.id}`,
        })
        return null
      }
    },
    [mutateAsync],
  )
  const pending = mutation.isPending ? (mutation.variables?.id ?? null) : null
  return {
    // A trigger is a standing permission to trade when the market says so,
    // and Fire now trades at once: every write goes through `gatedCall`, so
    // with Touch ID on the fingerprint comes first and a declined prompt
    // (already toasted) sends nothing and resolves null.
    approve: (trigger) => act('approve', trigger),
    reject: (trigger, reason) => act('reject', trigger, reason ? { reason } : {}),
    pause: (trigger) => act('pause', trigger),
    resume: (trigger) => act('resume', trigger),
    stop: (trigger, reason) => act('stop', trigger, reason ? { reason } : {}),
    fire: (trigger) => act('fire', trigger),
    pending,
    busy: mutation.isPending,
  }
}

/* ── Brackets: take-profit + stop-loss as one object (docs/brackets.md) ──── */

export type BracketAction = 'approve' | 'reject' | 'pause' | 'resume' | 'stop' | 'fire'

/** Operator writes on one bracket: both legs at once. Every answer is the refreshed payload. */
export interface BracketActions {
  /** Asks for Touch ID first when Settings › Security says so; null when declined. */
  approve: (bracket: Bracket) => Promise<BracketPayload | null>
  reject: (bracket: Bracket, reason?: string) => Promise<BracketPayload | null>
  pause: (bracket: Bracket) => Promise<BracketPayload | null>
  resume: (bracket: Bracket) => Promise<BracketPayload | null>
  stop: (bracket: Bracket, reason?: string) => Promise<BracketPayload | null>
  /**
   * "Sell now" / "Notify now": one leg fired at once, the given one or else
   * the nearest (the engine picks); the sibling goes on hold. Asks for Touch
   * ID like an approval: it trades at once.
   */
  fire: (bracket: Bracket, leg?: BracketLeg) => Promise<BracketPayload | null>
  /** The bracket with a write in flight, or null. */
  pending: string | null
  busy: boolean
}

const BRACKET_DONE_KEYS: Record<Exclude<BracketAction, 'fire'>, MessageKey> = {
  approve: 'trading.bracket.toast.approved',
  reject: 'trading.bracket.toast.rejected',
  pause: 'trading.bracket.toast.paused',
  resume: 'trading.bracket.toast.resumed',
  stop: 'trading.bracket.toast.stopped',
}

/** The Sell now answer, said as what the fire did; a skip never toasts a green check. */
export function bracketFireToast(res: BracketPayload | null | undefined, bracket: Bracket): void {
  const name = res?.bracket?.name || bracket.name
  const id = `bracket-${bracket.id}`
  const fire = answeredBracketFire(res?.fire, res?.bracket)
  const why = (key: MessageKey) => `${t(key)}${fire?.reason ? `: ${fire.reason}` : ''} · ${name}`
  switch (fire?.status) {
    case 'alerted':
      toast.success(`${t('trading.bracket.toast.alerted')} · ${name}`, { id })
      return
    case 'filled':
      toast.success(`${t('trading.bracket.toast.filled')} · ${name}`, { id })
      return
    case 'pending':
      toast.success(`${t('trading.bracket.toast.placed')} · ${name}`, { id })
      return
    case 'parked':
      toast.info(`${t('trading.bracket.toast.parked')} · ${name}`, { id })
      return
    case 'skipped':
      toast.warning(why('trading.bracket.toast.skipped'), { id })
      return
    case 'failed':
      toast.error(why('trading.bracket.toast.fireFailed'), { id })
      return
    case 'expired':
    case 'rejected':
      toast.warning(why('trading.bracket.toast.void'), { id })
      return
    default:
      toast.info(`${t('trading.bracket.toast.noFire')} · ${name}`, { id })
  }
}

/**
 * The bracket controls the desk offers (the Missions rows, the approval
 * card). One write acts on both legs; each toasts its own outcome, keyed by
 * the bracket so a second click replaces the first toast.
 */
export function useBracketActions(): BracketActions {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const mutation = useMutation({
    mutationFn: ({
      method,
      params,
      ctx,
    }: {
      method: string
      params: Record<string, unknown>
      id: string
      ctx?: WriteContext
    }) => gatedCall<BracketPayload>((m, p) => rpc.call(m, p), method, params, ctx),
    // The answer is the refreshed bracket: the Missions row shows it at once
    // (onSuccess is awaited before onSettled, so the sweep's refetch is not
    // the one cancelled). Then both lists move — the bracket, and its legs
    // behind every trigger read — and both keys sit under the `trading`
    // prefix this sweeps.
    onSuccess: (res) =>
      primeTradingList(queryClient, TRADING_KEYS.bracket, 'brackets', res?.bracket),
    onSettled: () => invalidateTrading(queryClient),
  })
  const { mutateAsync } = mutation
  const act = useCallback(
    async (
      action: BracketAction,
      bracket: Bracket,
      extra: Record<string, unknown> = {},
    ): Promise<BracketPayload | null> => {
      try {
        const res = await mutateAsync({
          method: `trading.bracket.${action}`,
          params: { bracketId: bracket.id, ...approvalEcho(action, bracket), ...extra },
          id: bracket.id,
          ctx: { bracket },
        })
        if (action === 'fire') bracketFireToast(res, bracket)
        else
          toast.success(`${t(BRACKET_DONE_KEYS[action])} · ${res?.bracket?.name || bracket.name}`, {
            id: `bracket-${bracket.id}`,
          })
        return res ?? null
      } catch (err) {
        if (isTouchIdDeclined(err)) return null
        toast.error(`${t('trading.bracket.toast.failed')}: ${errorText(err)}`, {
          id: `bracket-${bracket.id}`,
        })
        return null
      }
    },
    [mutateAsync],
  )
  const pending = mutation.isPending ? (mutation.variables?.id ?? null) : null
  return {
    // One decision arms both legs, and Sell now trades at once: every write
    // goes through `gatedCall`, so with Touch ID on the fingerprint comes
    // first and a declined prompt (already toasted) sends nothing.
    approve: (bracket) => act('approve', bracket),
    reject: (bracket, reason) => act('reject', bracket, reason ? { reason } : {}),
    pause: (bracket) => act('pause', bracket),
    resume: (bracket) => act('resume', bracket),
    stop: (bracket, reason) => act('stop', bracket, reason ? { reason } : {}),
    fire: (bracket, leg) => act('fire', bracket, leg ? { leg } : {}),
    pending,
    busy: mutation.isPending,
  }
}
