import { describe, expect, it } from 'vitest'
import { commitSecrets, secretsHash, secretsMessage } from './secrets-commitment'

// The same vector as `tests/test_gateway/test_signed_requests.py`
// (`VECTOR_SALT`, `VECTOR_SECRETS`, `VECTOR_HASH`): the gateway and every
// signer must build these bytes.
const SALT = Uint8Array.from({ length: 32 }, (_, i) => i)
const SECRETS = {
  privateKeys: ['0xaa', '0xbb'],
  password: 'correct horse',
  value: 'café ✓',
}
const HASH = '1a08dd6b06507420d44bfbe40b6cd2c0a9e0fa06627c11f52015c238745f4a45'
const EMPTY_HASH = '1a7591118677f18dfad69181d778bd510b29704fcc4ad142a3c4b1546bb34494'

const hex = (bytes: Uint8Array) =>
  Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')

function fromB64url(text: string): Uint8Array {
  const plain = atob(text.replace(/-/g, '+').replace(/_/g, '/'))
  return Uint8Array.from(plain, (c) => c.charCodeAt(0))
}

describe('secretsHash', () => {
  it('is the gateway’s commitment, byte for byte', async () => {
    expect(await secretsHash(SALT, SECRETS)).toBe(HASH)
    expect(await secretsHash(SALT, {})).toBe(EMPTY_HASH)
    const message = secretsMessage(SALT, SECRETS)
    expect(new TextDecoder().decode(message.slice(0, 34))).toBe(
      'agentos/device-request-secrets/v1\0',
    )
    // After the context and the salt: three names, the first `password`.
    expect(hex(message.slice(66, 78))).toBe(
      '00000003' + '00000008' + hex(new TextEncoder().encode('pass')),
    )
  })

  it('tells a string from a list, and takes no other value', async () => {
    expect(await secretsHash(SALT, { password: 'x' })).not.toBe(
      await secretsHash(SALT, { password: ['x'] }),
    )
    expect(() => secretsMessage(SALT, { password: 1 })).toThrow()
    expect(() => secretsMessage(SALT.slice(0, 16), {})).toThrow()
  })

  it('refuses a lone surrogate before hashing, as the gateway does', async () => {
    // `TextEncoder` would hash U+FFFD in its place, a value nobody typed.
    for (const lone of ['\ud800', 'a\udc00', '\udbff\ud800'])
      for (const secrets of [{ password: lone }, { privateKeys: ['0xaa', lone] }])
        expect(() => secretsMessage(SALT, secrets)).toThrow('not valid UTF-8')
    await expect(commitSecrets({ password: '\ud800' })).rejects.toThrow('not valid UTF-8')
    // A whole pair, and U+FFFD typed as itself, are text.
    expect(await secretsHash(SALT, { password: '\ud83d\ude00' })).toBe(
      await secretsHash(SALT, { password: '😀' }),
    )
    expect(() => secretsMessage(SALT, { password: '\ufffd' })).not.toThrow()
  })

  it('does not depend on the order of the names, only of a list’s items', async () => {
    const reordered = {
      value: SECRETS.value,
      password: SECRETS.password,
      privateKeys: SECRETS.privateKeys,
    }
    expect(await secretsHash(SALT, reordered)).toBe(HASH)
    const swapped = { ...SECRETS, privateKeys: ['0xbb', '0xaa'] }
    expect(await secretsHash(SALT, swapped)).not.toBe(HASH)
  })

  it('draws a new salt each time and sends it as base64url', async () => {
    const a = await commitSecrets({ password: 'pw' })
    const b = await commitSecrets({ password: 'pw' })
    expect(a.secretsSalt).not.toBe(b.secretsSalt)
    expect(a.secretsSalt).toMatch(/^[A-Za-z0-9_-]{43}$/)
    expect(a.secretsHash).toBe(await secretsHash(fromB64url(a.secretsSalt), { password: 'pw' }))
  })
})
