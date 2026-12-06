/**
 * What a signed request's statement says about the passwords and keys sent
 * beside it (`gateway/signed_requests.py`, `secrets_message`).
 *
 * The secrets never go in the signed params: an unsalted hash of a password
 * in a stored statement would be a way to test guesses offline. They still
 * have to be bound to the signature, or whatever relays the envelope after
 * the yes could swap them. So the statement carries `secretsHash`, the
 * SHA-256 of
 *
 *     "agentos/device-request-secrets/v1\0" + salt (32 bytes) + u32(count)
 *     + per name, sorted: u32(len) name, then 0x00 u32(len) value
 *                                         or 0x01 u32(n) (u32(len) item)*
 *
 * (every u32 big-endian, every length in UTF-8 bytes), over an empty block
 * too, and the salt travels beside the statement as `secretsSalt`. It is
 * drawn here for each request, and the gateway keeps it nowhere.
 *
 * Imports nothing: the desktop app's renderer bundles it as it is.
 */

const SECRETS_CONTEXT = 'agentos/device-request-secrets/v1\0'
export const SECRETS_SALT_BYTES = 32
/**
 * The statement form signed here, the one with `secretsHash`, as
 * `devices.challenge` names it (`signed_requests.STATEMENT_VERSION`). A
 * gateway that names none is older, and would refuse what is signed here.
 */
export const STATEMENT_VERSION = 2

/** Which side must be updated before a request can be signed, or `null`. */
export function statementMismatch(version: unknown): 'gateway' | 'app' | null {
  if (version === STATEMENT_VERSION) return null
  return typeof version === 'number' && version > STATEMENT_VERSION ? 'app' : 'gateway'
}

function u32(n: number): Uint8Array {
  const out = new Uint8Array(4)
  new DataView(out.buffer).setUint32(0, n)
  return out
}

/** Half of a surrogate pair with no other half: no UTF-8 spells it. */
const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/

/**
 * The bytes `secretsHash` is the SHA-256 of. Throws for a value that is not
 * text, and for text with a lone surrogate: `TextEncoder` would hash U+FFFD
 * in its place, a value nobody typed, where the gateway refuses it.
 */
export function secretsMessage(salt: Uint8Array, secrets: Record<string, unknown>): Uint8Array {
  if (salt.length !== SECRETS_SALT_BYTES) throw new Error('secretsSalt must be 32 bytes')
  const encoder = new TextEncoder()
  const parts: Uint8Array[] = [encoder.encode(SECRETS_CONTEXT), salt]
  const field = (text: string) => {
    if (LONE_SURROGATE.test(text)) throw new Error('signed.secrets is not valid UTF-8 text')
    const data = encoder.encode(text)
    parts.push(u32(data.length), data)
  }
  // Secret names are ASCII, so this order is the gateway's (Python's `sorted`).
  const names = Object.keys(secrets).sort()
  parts.push(u32(names.length))
  for (const name of names) {
    const value = secrets[name]
    field(name)
    if (typeof value === 'string') {
      parts.push(Uint8Array.of(0))
      field(value)
    } else if (Array.isArray(value) && value.every((item) => typeof item === 'string')) {
      parts.push(Uint8Array.of(1), u32(value.length))
      for (const item of value as string[]) field(item)
    } else {
      throw new Error(`secrets.${name} must be a string or a list of strings`)
    }
  }
  const out = new Uint8Array(parts.reduce((n, part) => n + part.length, 0))
  let at = 0
  for (const part of parts) {
    out.set(part, at)
    at += part.length
  }
  return out
}

export async function secretsHash(
  salt: Uint8Array,
  secrets: Record<string, unknown>,
): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', secretsMessage(salt, secrets))
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('')
}

/**
 * A fresh salt and the commitment to `secrets` under it: `secretsHash` goes
 * in the statement, `secretsSalt` (base64url) beside it in the envelope.
 */
export async function commitSecrets(
  secrets: Record<string, unknown>,
): Promise<{ secretsHash: string; secretsSalt: string }> {
  const salt = crypto.getRandomValues(new Uint8Array(SECRETS_SALT_BYTES))
  const hash = await secretsHash(salt, secrets)
  const secretsSalt = btoa(String.fromCharCode(...salt))
    .replace(/\+/g, '-')
    .replace(/\//g, '_')
    .replace(/=+$/, '')
  return { secretsHash: hash, secretsSalt }
}
