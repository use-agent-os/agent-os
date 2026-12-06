/**
 * A request signed by this browser's passkey.
 *
 * A gateway that asks for paired devices does not take a browser's session
 * as a yes for anything that spends, reveals or reconfigures: it answers
 * `device.signature_required`, and the request has to come back signed
 * (`gateway/signed_requests.py`). For a passkey the signature is a WebAuthn
 * assertion whose challenge is the hash of the statement:
 *
 *     statement = JSON { gatewayId, deviceId, method, paramsHash, secretsHash, nonce, expiresAt }
 *     challenge = SHA-256("agentos/device-request/v1\0" + statement)
 *
 * The console first shows the user every value the signature covers
 * (`useSignPrompt`, drawn by `SignRequestSheet`) and asks the passkey only on
 * their tap. The nonce is fetched when the sheet opens, not on the tap: a
 * browser may refuse `navigator.credentials` once a network round trip has
 * come between the two. A dismissed prompt signs nothing, and the next tap
 * uses a fresh nonce.
 *
 * Passwords and keys are never part of the signed params (a hash of them
 * would be a way to test guesses): they travel beside the signature, in
 * `secrets`, and the statement commits to them under a salt drawn for this
 * request (`secrets-commitment`).
 */
import { t } from '@/i18n'
import '@/i18n/en/webSign'
import { readUnlockTerms } from './chat-unlock'
import { b64url, fromB64url } from './device-webauthn'
import { commitSecrets, statementMismatch } from './secrets-commitment'
import { useSignPrompt, type SignRow } from './sign-prompt'
import {
  configTurnsDevicesOff,
  describeRequest,
  DEVICES_OFF,
  hiddenShown,
  CHAT_UNLOCK,
  isApproval,
  isPromptAnswer,
  needsWords,
  secretParamNames,
  printable,
  SECRET_PARAM_NAMES,
  under,
  type UnlockTerms,
} from './sign-terms'

type Call = <T = unknown>(method: string, params?: Record<string, unknown>) => Promise<T>

const REQUEST_CONTEXT = 'agentos/device-request/v1\0'
/** A nonce is good for two minutes; a held one is replaced well before that. */
const NONCE_REFRESH_MS = 90_000

/** Sent beside the signed params, never inside them (`signed_requests.SECRET_PARAMS`). */
export const SECRET_PARAMS = SECRET_PARAM_NAMES

/** How each approval names its subject, and where its terms are read. */
const APPROVAL_READS: Readonly<Record<string, { id: string; get: string; key: string }>> = {
  'trading.orders.approve': { id: 'orderId', get: 'trading.orders.get', key: 'order' },
  'trading.dca.approve': { id: 'mandateId', get: 'trading.dca.get', key: 'mandate' },
  'trading.trigger.approve': { id: 'triggerId', get: 'trading.trigger.get', key: 'trigger' },
  'trading.bracket.approve': { id: 'bracketId', get: 'trading.bracket.get', key: 'bracket' },
}

const str = (value: unknown): string => (typeof value === 'string' ? value : '')

function held(approval: unknown): { digest: string; canonical: string } | null {
  const { digest, canonical } = (approval ?? {}) as { digest?: unknown; canonical?: unknown }
  return str(digest) && str(canonical)
    ? { digest: str(digest).toLowerCase(), canonical: str(canonical) }
    : null
}

/**
 * The terms one approval agrees to, read from the gateway now: the canonical
 * text and its digest. The text is checked against the digest here, so what
 * the sheet shows is what the digest in the signed params covers. A digest
 * the caller already sent (the one its card showed) must be this one: terms
 * that changed since the card was drawn are not signed. For a prompt, also
 * the chat it came from (`sessionKey`, '' when the queue names none).
 */
async function approvalTerms(
  call: Call,
  method: string,
  params: Record<string, unknown>,
): Promise<{ digest: string; canonical: Record<string, unknown>; sessionKey: string }> {
  let read: { digest: string; canonical: string } | null
  let sessionKey = ''
  if (isPromptAnswer(method)) {
    // What an agent asked, as the gateway holds it now: the queue's own row.
    const res = await call<{ pending?: unknown }>('approval.list', { display: true })
    const rows = Array.isArray(res?.pending) ? (res.pending as { id?: unknown }[]) : []
    const row = rows.find((item) => item && str(item.id) && item.id === params.id) as
      { approval?: unknown; sessionKey?: unknown } | undefined
    read = held(row?.approval)
    sessionKey = str(row?.sessionKey)
  } else {
    const spec = APPROVAL_READS[method]
    if (!spec) throw new Error(t('webSign.noTerms'))
    const res = await call<Record<string, unknown>>(spec.get, { [spec.id]: params[spec.id] })
    const subject = (res?.[spec.key] ?? {}) as { approval?: unknown; batchId?: unknown }
    read = held(subject.approval)
    const batchId = str(subject.batchId)
    if (method === 'trading.orders.approve' && batchId) {
      // One approve runs every leg: the digest is the batch's.
      const batch = await call<{ approval?: unknown }>('trading.orders.batch', { batchId })
      read = held(batch?.approval)
    }
  }
  if (!read) throw new Error(t('webSign.noTerms'))
  const want = str(params.approvalDigest).toLowerCase()
  if (want && want !== read.digest) throw new Error(t('webSign.changed'))
  if (hex(await sha256(read.canonical)) !== read.digest) throw new Error(t('webSign.changed'))
  let parsed: unknown
  try {
    parsed = JSON.parse(read.canonical)
  } catch {
    throw new Error(t('webSign.noTerms'))
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed))
    throw new Error(t('webSign.noTerms'))
  return { digest: read.digest, canonical: parsed as Record<string, unknown>, sessionKey }
}

/** The user closed the sheet: nothing was signed and nothing was sent. */
export class SignCancelled extends Error {
  constructor() {
    super(t('webSign.cancelled'))
    this.name = 'SignCancelled'
  }
}

/**
 * Every value in `params`, flattened to `path: value` rows. Two different
 * params never give the same rows, but for a secret: a value is printed as
 * the JSON it is (a string in its quotes, with its escapes), in printable
 * ASCII, and a key that is not a plain name is quoted in brackets, so
 * `{"a.b": 1}` and `{a: {b: 1}}` read differently and no string can pass for
 * more rows.
 *
 * With `keys` (the keys that lead to `params`; `[]` at the top), a secret
 * is not printed: what sits under a key the gateway treats as secret (a
 * channel's `token`, a provider's `apiKey`) is said by its length, and an
 * address under `rpc_urls` by its host, in the words the sheet's own lines
 * use (`hiddenShown`). It is still in the text that is signed. A key written
 * as a dotted path counts by its segments, and an item of a list is reached
 * by its list's keys. Without `keys`, every value is printed: see
 * `requestRows` for which requests are read which way.
 */
export function describeParams(
  params: unknown,
  path = '',
  keys: readonly string[] | null = null,
): SignRow[] {
  const hidden = keys === null ? null : hiddenShown(params, keys)
  if (hidden !== null) return [{ path, value: hidden }]
  if (Array.isArray(params)) {
    if (params.length === 0) return [{ path, value: '[]' }]
    return params.flatMap((item, i) => describeParams(item, `${path}[${i}]`, keys))
  }
  if (params && typeof params === 'object') {
    const entries = Object.entries(params as Record<string, unknown>)
    if (entries.length === 0) return path ? [{ path, value: '{}' }] : []
    return entries.flatMap(([key, value]) =>
      describeParams(value, under(path, key), keys === null ? null : [...keys, ...key.split('.')]),
    )
  }
  return [{ path, value: printable(params) }]
}

/**
 * The requests whose values are settings and credentials: a config write,
 * and the setup forms and channel entries of `onboarding.*`. Only in these
 * is a value under a key named like a secret one (`token`, `apiKey`) a
 * secret. Everywhere else such a name is a term of the request: a trade's
 * `token` is the address of what is bought or sent, and the rows are where
 * its owner reads it, so every other request prints every value.
 */
export function carriesSettings(method: string): boolean {
  return (
    method === 'config.set' ||
    method === 'config.patch' ||
    method === 'config.apply' ||
    method.startsWith('onboarding.')
  )
}

/**
 * The rows of one request: its values, with secrets hidden where the request
 * carries settings (`carriesSettings`). `config.set` names its setting in
 * `path` and carries it in `value`: the value is reached by the path's keys,
 * so a key set that way is hidden as one set by `config.patch` is.
 */
export function requestRows(method: string, params: Record<string, unknown>): SignRow[] {
  if (!carriesSettings(method)) return describeParams(params)
  const at = method === 'config.set' && typeof params.path === 'string' ? params.path : null
  if (at === null) return describeParams(params, '', [])
  return Object.entries(params).flatMap(([key, value]) =>
    describeParams(value, under('', key), key === 'value' ? at.split('.') : [key]),
  )
}

async function sha256(data: string): Promise<ArrayBuffer> {
  return crypto.subtle.digest('SHA-256', new TextEncoder().encode(data))
}

function hex(data: ArrayBuffer): string {
  return Array.from(new Uint8Array(data), (b) => b.toString(16).padStart(2, '0')).join('')
}

interface Held {
  statement: string
  expiresAt: number
  options: PublicKeyCredentialRequestOptions
}

/** A nonce for `method`, and the passkey question that answers it. */
async function prepare(
  call: Call,
  method: string,
  paramsHash: string,
  secretsHash: string,
): Promise<Held> {
  const res = await call<Record<string, unknown>>('devices.challenge', { method })
  const { nonce, expiresAt, gatewayId, deviceId, credentialId, rpId } = res ?? {}
  if (
    typeof nonce !== 'string' ||
    typeof expiresAt !== 'number' ||
    typeof gatewayId !== 'string' ||
    typeof deviceId !== 'string'
  ) {
    throw new Error(t('webSign.failed'))
  }
  const outdated = statementMismatch(res.statementVersion)
  if (outdated)
    throw new Error(t(outdated === 'app' ? 'webSign.appOutdated' : 'webSign.gatewayOutdated'))
  if (typeof credentialId !== 'string' || !credentialId || typeof rpId !== 'string' || !rpId) {
    throw new Error(t('webSign.notPasskey'))
  }
  const statement = JSON.stringify({
    gatewayId,
    deviceId,
    method,
    paramsHash,
    secretsHash,
    nonce,
    expiresAt,
  })
  return {
    statement,
    expiresAt,
    options: {
      challenge: await sha256(REQUEST_CONTEXT + statement),
      rpId,
      allowCredentials: [{ type: 'public-key', id: fromB64url(credentialId) }],
      userVerification: 'required',
      timeout: 60_000,
    },
  }
}

/**
 * The signed form of one request, `{ signed: … }`, to send in place of
 * `params`. Opens the confirmation sheet and resolves once the passkey has
 * signed. Rejects with `SignCancelled` when the user closes the sheet, and
 * with an Error that says why when the request cannot be signed at all;
 * nothing was sent either way.
 */
export async function signWithPasskey(
  method: string,
  params: Record<string, unknown>,
  call: Call,
): Promise<Record<string, unknown>> {
  if (
    typeof window === 'undefined' ||
    window.isSecureContext !== true ||
    typeof navigator.credentials?.get !== 'function'
  ) {
    throw new Error(t('webSign.unsupported'))
  }
  // One sheet at a time: a second request waiting behind it would be signed
  // by a tap meant for the first.
  if (useSignPrompt.getState().prompt) throw new Error(t('webSign.busy'))

  const body: Record<string, unknown> = { ...params }
  const secrets: Record<string, unknown> = {}
  for (const name of secretParamNames(method)) {
    if (!Object.hasOwn(body, name)) continue
    // Left `undefined` is not given, as JSON would have dropped it.
    if (body[name] !== undefined) secrets[name] = body[name]
    delete body[name]
  }
  // What the request does, in words. An approval names its terms by a
  // digest, so they are read from the gateway and held to that digest first;
  // an approval whose terms cannot be shown is not signed. An unlock of a
  // chat (alone, or with a yes to a prompt) is worded from what the gateway
  // says it grants now, and is not signed when that cannot be read. Any
  // other request without words of its own is shown value by value.
  let canonical: Record<string, unknown> | null = null
  let unlock: UnlockTerms | null = null
  if (isApproval(method)) {
    const terms = await approvalTerms(call, method, body)
    body.approvalDigest = terms.digest
    canonical = terms.canonical
    if (isPromptAnswer(method) && body.unlock !== undefined) {
      unlock = await readUnlockTerms(call, terms.sessionKey)
      if (!unlock) throw new Error(t('webSign.noUnlock'))
    }
  } else if (method === CHAT_UNLOCK) {
    unlock = await readUnlockTerms(call, str(body.sessionKey))
    if (!unlock) throw new Error(t('webSign.noUnlock'))
  }
  // The text that is signed is fixed here, and everything the sheet shows is
  // read back from it: not from `params`, which its caller still holds and
  // could change, and which may hold what JSON drops or rewrites.
  const signedText = JSON.stringify(body)
  const signed = JSON.parse(signedText) as Record<string, unknown>
  const described = describeRequest(method, signed, canonical, unlock)
  if (!described.ok && (needsWords(method) || described.reason === 'invalid')) {
    throw new Error(t(described.reason === 'mismatch' ? 'webSign.changed' : 'webSign.noTerms'))
  }
  // A request with no words of its own is shown value by value. Turning
  // paired devices off is said in words even then.
  const lines = described.ok
    ? described.lines
    : configTurnsDevicesOff(method, signed)
      ? [DEVICES_OFF]
      : null
  const rows = requestRows(method, signed)
  // Checked again: the first check was before the terms were read.
  if (useSignPrompt.getState().prompt) throw new Error(t('webSign.busy'))
  const paramsHash = hex(await sha256(signedText))
  // One salt for this request, whichever nonce ends up signing it.
  const { secretsHash, secretsSalt } = await commitSecrets(secrets)

  return new Promise((resolve, reject) => {
    let held: Held | null = null
    let closed = false
    const patch = (
      change: Partial<NonNullable<ReturnType<typeof useSignPrompt.getState>['prompt']>>,
    ) => useSignPrompt.setState((s) => (s.prompt ? { prompt: { ...s.prompt, ...change } } : s))
    const finish = (settle: () => void) => {
      if (closed) return
      closed = true
      clearInterval(timer)
      useSignPrompt.setState({ prompt: null })
      settle()
    }
    /** Fetch a nonce; the one held stays usable until the new one lands. */
    const load = () => {
      prepare(call, method, paramsHash, secretsHash).then(
        (next) => {
          if (closed) return
          held = next
          if (useSignPrompt.getState().prompt?.phase === 'preparing') patch({ phase: 'ready' })
        },
        (err: unknown) => {
          // A refresh that failed while a good nonce is held changes nothing.
          if (held && held.expiresAt > Date.now()) return
          finish(() => reject(err instanceof Error ? err : new Error(String(err))))
        },
      )
    }
    const timer = setInterval(() => {
      if (useSignPrompt.getState().prompt?.phase !== 'asking') load()
    }, NONCE_REFRESH_MS)

    const confirm = () => {
      const now = held
      if (closed || useSignPrompt.getState().prompt?.phase !== 'ready') return
      held = null
      if (!now || now.expiresAt <= Date.now()) {
        patch({ phase: 'preparing' })
        load()
        return
      }
      patch({ phase: 'asking', problem: null })
      let asked: Promise<Credential | null>
      try {
        // Called in the tap's own turn: nothing is awaited before it.
        asked = navigator.credentials.get({ publicKey: now.options })
      } catch (err) {
        asked = Promise.reject(err instanceof Error ? err : new Error(String(err)))
      }
      asked
        .then((credential) => {
          const answer = (credential as PublicKeyCredential | null)?.response as
            AuthenticatorAssertionResponse | undefined
          if (!answer?.signature || !answer.authenticatorData || !answer.clientDataJSON) {
            throw new Error('no assertion')
          }
          finish(() =>
            resolve({
              signed: {
                params: signedText,
                statement: now.statement,
                signature: b64url(answer.signature),
                authenticatorData: b64url(answer.authenticatorData),
                clientDataJSON: b64url(answer.clientDataJSON),
                ...(Object.keys(secrets).length ? { secrets } : {}),
                secretsSalt,
              },
            }),
          )
        })
        .catch((err: unknown) => {
          if (closed) return
          const name = (err as { name?: unknown } | null)?.name
          // The nonce went into the prompt that failed: take a new one.
          patch({
            phase: 'preparing',
            problem: name === 'NotAllowedError' || name === 'AbortError' ? 'dismissed' : 'failed',
          })
          load()
        })
    }

    useSignPrompt.setState({
      prompt: {
        method,
        lines,
        rows,
        secrets: Object.keys(secrets),
        phase: 'preparing',
        problem: null,
        confirm,
        cancel: () => finish(() => reject(new SignCancelled())),
      },
    })
    load()
  })
}
