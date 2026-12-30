import { commitSecrets, statementMismatch } from '@/lib/secrets-commitment'
import { type RequestSigner } from '@/lib/ws-rpc'
import { t } from '~/i18n'
import { TouchIdDeclined, toastTouchIdFailure, useTouchIdPrompt } from '~/lib/biometric-gate'
import { desktopApi } from '~/lib/desktop-api'
import { useDeviceAccess } from '~/stores/device-access'

/**
 * Requests signed by this Mac's device key.
 *
 * A gateway on another machine does not take a paired connection as a yes:
 * approvals, resumes, key exports and minting a pairing code must each be
 * signed (`gateway/signed_requests.py`). The renderer takes a challenge and
 * hands main the request; main words the Touch ID sheet from the request
 * itself, asks, and signs (`main/request-signing.ts`). So for these calls
 * the sheet is main's, and Settings › Security's own prompt is skipped:
 * nobody is asked twice.
 */

/** What the gateway refuses unsigned from a device (`rpc/device_classes.py`). */
export const DEVICE_SIGNED_METHODS: ReadonlySet<string> = new Set([
  'devices.pair.mint',
  'learning.preferences.update',
  'trading.orders.approve',
  'trading.dca.approve',
  'trading.dca.resume',
  'trading.dca.update',
  'trading.trigger.approve',
  'trading.trigger.resume',
  'trading.bracket.approve',
  'trading.bracket.resume',
  'wallet.export',
  'wallet.exportBatch',
  'work.change.approve',
])

/** Sent beside the signed params, never inside them. */
const SECRET_PARAMS = [
  'password',
  'newPassword',
  'privateKey',
  'privateKeys',
  'keystoreJson',
  'keystorePassword',
] as const

/** An approval's digest and the text it hashes, as a card or a fetch holds them. */
export interface ShownApproval {
  digest?: string | null
  canonical?: string | null
}

type Call = (method: string, params: Record<string, unknown>) => Promise<unknown>

/** How each approval names its subject, and where its terms are read again. */
const APPROVALS: Readonly<Record<string, { id: string; get: string; key: string }>> = {
  'trading.orders.approve': { id: 'orderId', get: 'trading.orders.get', key: 'order' },
  'trading.dca.approve': { id: 'mandateId', get: 'trading.dca.get', key: 'mandate' },
  'trading.trigger.approve': { id: 'triggerId', get: 'trading.trigger.get', key: 'trigger' },
  'trading.bracket.approve': { id: 'bracketId', get: 'trading.bracket.get', key: 'bracket' },
}

/** Whether this connection is a paired device's, which signs `method` up front. */
export function signsRequest(method: string): boolean {
  const access = useDeviceAccess.getState()
  return access.proved && !!access.gatewayId && DEVICE_SIGNED_METHODS.has(method)
}

const str = (value: unknown): string => (typeof value === 'string' ? value : '')

function complete(approval: unknown): { digest: string; canonical: string } | null {
  const { digest, canonical } = (approval ?? {}) as ShownApproval
  return str(digest) && str(canonical)
    ? { digest: str(digest).toLowerCase(), canonical: str(canonical) }
    : null
}

/**
 * The digest and canonical text one approval signs. What the card showed
 * wins; a card that held only the digest (or nothing) has the terms read
 * again from the gateway. Main checks the text against the digest either
 * way, so terms that changed after the card was drawn are not signed.
 */
async function approvalTerms(
  call: Call,
  method: string,
  params: Record<string, unknown>,
  shown: readonly (ShownApproval | null | undefined)[],
): Promise<{ digest: string; canonical: string }> {
  const want = str(params.approvalDigest).toLowerCase()
  for (const candidate of shown) {
    const held = complete(candidate)
    if (held && (!want || held.digest === want)) return held
  }
  const spec = APPROVALS[method]
  if (!spec) throw new Error(t('trading.sign.noTerms'))
  const res = (await call(spec.get, { [spec.id]: params[spec.id] })) as Record<string, unknown>
  const subject = (res?.[spec.key] ?? {}) as { approval?: unknown; batchId?: unknown }
  let read = complete(subject.approval)
  const batchId = str(subject.batchId)
  if (method === 'trading.orders.approve' && batchId) {
    // One approve runs every leg: the digest is the batch's.
    const batch = (await call('trading.orders.batch', { batchId })) as { approval?: unknown }
    read = complete(batch?.approval)
  }
  if (!read) throw new Error(t('trading.sign.noTerms'))
  if (want && read.digest !== want) throw new Error(t('trading.sign.changed'))
  return read
}

/** What is asking, for `useTouchIdPrompt` (the keys `TRADING_WRITE_GATES` uses). */
function promptKey(method: string, params: Record<string, unknown>): string | null {
  if (str(params.orderId)) return str(params.orderId)
  if (str(params.mandateId)) return `mandate:${str(params.mandateId)}`
  if (str(params.triggerId)) return `trigger:${str(params.triggerId)}`
  if (str(params.bracketId)) return `bracket:${str(params.bracketId)}`
  if (str(params.ticketId)) return `ticket:${str(params.ticketId)}`
  if (method === 'wallet.exportBatch') return 'wallet:batch'
  if (str(params.address)) return `wallet:${str(params.address).toLowerCase()}`
  return null
}

/**
 * The signed form of one request: `{ signed: { params, statement, signature,
 * secrets?, secretsSalt } }`, to send in place of `params`. Throws `TouchIdDeclined`
 * (already toasted) when the sheet did not confirm, and an Error that says
 * why when the request could not be signed; nothing was sent either way.
 */
export async function signRequestParams(
  call: Call,
  method: string,
  params: Record<string, unknown>,
  shown: readonly (ShownApproval | null | undefined)[] = [],
): Promise<Record<string, unknown>> {
  const bridge = desktopApi().device
  if (typeof bridge?.signRequest !== 'function') throw new Error(t('trading.sign.failed'))
  const body: Record<string, unknown> = { ...params }
  const secrets: Record<string, unknown> = {}
  for (const name of SECRET_PARAMS) {
    if (!Object.hasOwn(body, name)) continue
    // Left `undefined` is not given, as JSON would have dropped it.
    if (body[name] !== undefined) secrets[name] = body[name]
    delete body[name]
  }
  let canonical: string | null = null
  if (Object.hasOwn(APPROVALS, method)) {
    const terms = await approvalTerms(call, method, body, shown)
    body.approvalDigest = terms.digest
    canonical = terms.canonical
  }
  const challenge = (await call('devices.challenge', { method })) as Record<string, unknown>
  const gatewayId = str(challenge?.gatewayId)
  const nonce = str(challenge?.nonce)
  const expiresAt = typeof challenge?.expiresAt === 'number' ? challenge.expiresAt : 0
  if (!gatewayId || !nonce || !expiresAt) throw new Error(t('trading.sign.failed'))
  const outdated = statementMismatch(challenge.statementVersion)
  if (outdated) {
    throw new Error(
      t(outdated === 'app' ? 'trading.sign.appOutdated' : 'trading.sign.gatewayOutdated'),
    )
  }
  const paramsText = JSON.stringify(body)
  // The statement main builds commits to the secrets under a salt drawn
  // here; main gets the commitment, never the secrets.
  const { secretsHash, secretsSalt } = await commitSecrets(secrets)
  useTouchIdPrompt.setState({ key: promptKey(method, params) })
  let result: Awaited<ReturnType<typeof bridge.signRequest>>
  try {
    result = await bridge.signRequest({
      gatewayId,
      method,
      paramsText,
      secretsHash,
      nonce,
      expiresAt,
      canonical,
    })
  } catch {
    result = { ok: false, reason: 'failed' }
  } finally {
    useTouchIdPrompt.setState({ key: null })
  }
  if (!result.ok) {
    switch (result.reason) {
      case 'cancelled':
      case 'unavailable':
        toastTouchIdFailure(method.startsWith('wallet.') ? 'vault' : 'approve', {
          ok: false,
          reason: result.reason,
        })
        throw new TouchIdDeclined()
      case 'declined':
        // Their own Cancel, in main's dialog: nothing to tell them.
        throw new TouchIdDeclined()
      case 'unsupported':
        throw new Error(t('trading.sign.unsupported'))
      case 'mismatch':
        throw new Error(t('trading.sign.changed'))
      case 'not_paired':
        throw new Error(t('trading.sign.notPaired'))
      case 'expired':
        throw new Error(t('trading.sign.expired'))
      default:
        throw new Error(t('trading.sign.failed'))
    }
  }
  return {
    signed: {
      params: paramsText,
      statement: result.statement,
      signature: result.signature,
      ...(Object.keys(secrets).length ? { secrets } : {}),
      secretsSalt,
    },
  }
}

/**
 * For `WsRpcClient.setRequestSigner`: a request the gateway refused unsigned
 * (one this file does not list, or one sent outside the trading store) is
 * signed and sent again. Not a paired device: the refusal stands.
 */
export const deviceRequestSigner: RequestSigner = async (method, params, call) => {
  const access = useDeviceAccess.getState()
  if (!access.proved || !access.gatewayId) return null
  return signRequestParams((m, p) => call(m, p), method, params)
}
