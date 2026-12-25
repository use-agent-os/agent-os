import { createHash, createPublicKey, verify } from 'node:crypto'
import { mkdtempSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { describe, expect, it, vi } from 'vitest'
import { CONNECT_CONFIRM_TTL_MS, ConnectGate, DeviceKeyStore, hostOf } from './device-key'
import type { SafeStorageLike } from './gateway/vault-kek'

/** A keychain stand-in: "encryption" is a tag plus a reversible transform. */
function fakeStorage(tag = 'k1', available = true): SafeStorageLike {
  return {
    isEncryptionAvailable: () => available,
    encryptString: (text) => Buffer.from(`${tag}:${Buffer.from(text).toString('base64')}`),
    decryptString: (blob) => {
      const [seenTag, body] = blob.toString().split(':')
      if (seenTag !== tag || !body) throw new Error('wrong key')
      return Buffer.from(body, 'base64').toString()
    },
  }
}

function tmpFile(): string {
  return path.join(mkdtempSync(path.join(os.tmpdir(), 'agentos-dev-')), 'nested', 'device-key.bin')
}

/** The verifying key for a 65-byte SEC1 point, as the gateway rebuilds it. */
function publicKeyOf(sec1: Buffer) {
  return createPublicKey({
    format: 'jwk',
    key: {
      kty: 'EC',
      crv: 'P-256',
      x: sec1.subarray(1, 33).toString('base64url'),
      y: sec1.subarray(33).toString('base64url'),
    },
  })
}

const PAIRED_AT = 'wss://box.example/ws'

describe('DeviceKeyStore', () => {
  it('makes a P-256 key once and names the device by its public key', () => {
    const file = tmpFile()
    const info = new DeviceKeyStore(file, fakeStorage()).info()!
    const sec1 = Buffer.from(info.publicKey, 'base64url')
    expect(sec1).toHaveLength(65)
    expect(sec1[0]).toBe(0x04)
    expect(info.deviceId).toBe(createHash('sha256').update(sec1).digest('hex').slice(0, 16))
    // A second launch reads the same key back.
    expect(new DeviceKeyStore(file, fakeStorage()).info()).toEqual(info)
  })

  it('stores only the sealed form, readable by the user alone', () => {
    const file = tmpFile()
    new DeviceKeyStore(file, fakeStorage()).info()
    expect(readFileSync(file).toString()).not.toContain('PRIVATE KEY')
    expect(statSync(file).mode & 0o777).toBe(0o600)
  })

  it('has no key without a keychain, or under one that cannot open the file', () => {
    const file = tmpFile()
    expect(new DeviceKeyStore(file, fakeStorage('k1', false)).info()).toBeNull()
    const first = new DeviceKeyStore(file, fakeStorage('k1')).info()!
    // Another keychain entry cannot read it: a new key, never the old one half-read.
    const other = new DeviceKeyStore(file, fakeStorage('k2')).info()!
    expect(other.deviceId).not.toBe(first.deviceId)
  })

  it('replaces a file that is not a key', () => {
    const file = tmpFile()
    const storage = fakeStorage()
    new DeviceKeyStore(file, storage).info()
    writeFileSync(file, storage.encryptString('{"privateKey":"nope"}'))
    expect(new DeviceKeyStore(file, storage).info()).not.toBeNull()
  })

  it('can retry the original proof only for the same normalized endpoint', () => {
    const store = new DeviceKeyStore(tmpFile(), fakeStorage())
    const info = store.info()!
    const token = 'dt1_' + 'a'.repeat(64)
    const url = 'wss://box.example:443/ws'
    expect(store.remember('gw', 1, 'wss://box.example/ws', info.publicKey, token)).toBe(true)
    expect(store.signConnect('gw', 'n', url)?.token).toBe(token)
    const retry = store.signConnect('gw', 'n2', url, undefined, true)!
    expect(retry.token).toBeUndefined()
    const key = publicKeyOf(Buffer.from(info.publicKey, 'base64url'))
    expect(
      verify(
        'sha256',
        Buffer.from('agentos/device-connect/v1\0gw\0n2'),
        { key, dsaEncoding: 'ieee-p1363' },
        Buffer.from(retry.signature, 'base64url'),
      ),
    ).toBe(true)
    expect(store.signConnect('gw', 'n', 'wss://box.example:444/ws', undefined, true)).toBeNull()
    expect(store.signConnect('gw', 'n', url)?.token).toBe(token)
  })

  it('binds the device token to the challenge, client and exact paired endpoint after restart', () => {
    const file = tmpFile()
    const store = new DeviceKeyStore(file, fakeStorage())
    const info = store.info()!
    const token = 'dt1_' + 'a'.repeat(64)
    expect(store.remember('gw-1', 2, PAIRED_AT, info.publicKey, token)).toBe(true)
    const loaded = new DeviceKeyStore(file, fakeStorage())
    expect(loaded.signConnect('gw-1', 'n', PAIRED_AT + '/other')).toBeNull()
    const proof = loaded.signConnect('gw-1', 'n', PAIRED_AT)!
    expect(proof.token).toBe(token)
    const message = Buffer.from(
      'agentos/device-connect/v2\0' +
        JSON.stringify([
          'gw-1',
          'n',
          info.deviceId,
          'agentos-desktop',
          'operator',
          token,
          'darwin',
        ]),
    )
    const key = publicKeyOf(Buffer.from(info.publicKey, 'base64url'))
    expect(
      verify(
        'sha256',
        message,
        { key, dsaEncoding: 'ieee-p1363' },
        Buffer.from(proof.signature, 'base64url'),
      ),
    ).toBe(true)
  })

  it('signs the connect challenge of a paired gateway, r||s over the fixed message', () => {
    const store = new DeviceKeyStore(tmpFile(), fakeStorage())
    const info = store.info()!
    expect(store.remember('gw-1', 3, PAIRED_AT)).toBe(true)
    const proof = store.signConnect('gw-1', 'nonce-abc', PAIRED_AT)!
    expect(proof.deviceId).toBe(info.deviceId)
    const signature = Buffer.from(proof.signature, 'base64url')
    expect(signature).toHaveLength(64)
    const message = Buffer.concat([
      Buffer.from('agentos/device-connect/v1\0'),
      Buffer.from('gw-1'),
      Buffer.from([0]),
      Buffer.from('nonce-abc'),
    ])
    const key = publicKeyOf(Buffer.from(info.publicKey, 'base64url'))
    expect(verify('sha256', message, { key, dsaEncoding: 'ieee-p1363' }, signature)).toBe(true)
    // Not a signature over another gateway's challenge.
    const other = Buffer.concat([
      Buffer.from('agentos/device-connect/v1\0'),
      Buffer.from('gw-2'),
      Buffer.from([0]),
      Buffer.from('nonce-abc'),
    ])
    expect(verify('sha256', other, { key, dsaEncoding: 'ieee-p1363' }, signature)).toBe(false)
  })

  it('signs nothing for a gateway it is not paired with, or for a malformed challenge', () => {
    const store = new DeviceKeyStore(tmpFile(), fakeStorage())
    store.info()
    expect(store.signConnect('gw-1', 'nonce', PAIRED_AT)).toBeNull()
    store.remember('gw-1', 0, PAIRED_AT)
    expect(store.standing('gw-1', PAIRED_AT)).toBe('paired')
    expect(store.signConnect('gw-2', 'nonce', PAIRED_AT)).toBeNull()
    for (const bad of ['', 'a\0b', 'with space', 'x'.repeat(300), 7, null, undefined]) {
      expect(store.signConnect('gw-1', bad, PAIRED_AT)).toBeNull()
      expect(store.signConnect(bad, 'nonce', PAIRED_AT)).toBeNull()
      expect(store.remember(bad, 1, PAIRED_AT)).toBe(false)
    }
    // A name that is on every object is not a pairing.
    expect(store.standing('constructor', PAIRED_AT)).toBe('not_paired')
    expect(store.signConnect('constructor', 'nonce', PAIRED_AT)).toBeNull()
  })

  it('keeps pairings across launches and forgets one on request', () => {
    const file = tmpFile()
    const first = new DeviceKeyStore(file, fakeStorage())
    first.remember('gw-1', 2, PAIRED_AT)
    const second = new DeviceKeyStore(file, fakeStorage())
    expect(second.standing('gw-1', PAIRED_AT)).toBe('paired')
    expect(second.info()).toEqual(first.info())
    expect(second.forget('gw-1')).toBe(true)
    expect(second.forget('gw-1')).toBe(false)
    expect(new DeviceKeyStore(file, fakeStorage()).signConnect('gw-1', 'n', PAIRED_AT)).toBeNull()
  })

  it('signs only at the address the gateway was paired at', () => {
    // A server this app was pointed at by mistake can relay the real
    // gateway's challenge; it must not be handed a signature for it.
    const file = tmpFile()
    const store = new DeviceKeyStore(file, fakeStorage())
    expect(store.remember('gw-1', 0, 'wss://Box.Example./ws')).toBe(true)
    expect(store.standing('gw-1', 'ws://box.example:18789/ws')).toBe('paired')
    expect(store.signConnect('gw-1', 'nonce', 'https://box.example')).not.toBeNull()
    for (const elsewhere of ['wss://evil.example/ws', 'box.example', '', null, 7]) {
      expect(store.standing('gw-1', elsewhere)).toBe('host_mismatch')
      expect(store.signConnect('gw-1', 'nonce', elsewhere)).toBeNull()
    }
    expect(store.standing('gw-2', PAIRED_AT)).toBe('not_paired')
    // The host is kept across launches and across a new epoch.
    store.noteEpoch('gw-1', 4)
    const again = new DeviceKeyStore(file, fakeStorage())
    expect(again.standing('gw-1', PAIRED_AT)).toBe('paired')
    // An address that names no host pairs nothing.
    expect(store.remember('gw-3', 0, 'not a url')).toBe(false)
    expect(hostOf('wss://[::1]:18789/ws')).toBe('[::1]')
  })

  it('makes a new key without writing it, and keeps the old one until a gateway pairs the new', () => {
    const file = tmpFile()
    const store = new DeviceKeyStore(file, fakeStorage())
    const old = store.info()!
    store.remember('gw-1', 2, PAIRED_AT)
    const before = readFileSync(file)

    const fresh = store.renew()!
    expect(fresh.deviceId).not.toBe(old.deviceId)
    // Nothing on disk changed, and this Mac is still the old key everywhere.
    expect(readFileSync(file).equals(before)).toBe(true)
    expect(store.info()).toEqual(old)
    expect(store.standing('gw-1', PAIRED_AT)).toBe('paired')
    expect(store.signConnect('gw-1', 'nonce', PAIRED_AT)?.deviceId).toBe(old.deviceId)
    // A key that is neither the stored one nor the new one pairs nothing.
    expect(store.remember('gw-2', 1, 'wss://other.example/ws', 'someone-elses')).toBe(false)
    expect(store.remember('gw-2', 1, 'wss://other.example/ws', 7)).toBe(false)
    expect(readFileSync(file).equals(before)).toBe(true)
    // The app closed before any gateway paired the new key: it is gone.
    const relaunched = new DeviceKeyStore(file, fakeStorage())
    expect(relaunched.info()).toEqual(old)
    expect(relaunched.remember('gw-2', 1, 'wss://other.example/ws', fresh.publicKey)).toBe(false)
    expect(readFileSync(file).equals(before)).toBe(true)

    // The gateway paired the new key: now it is the one key on disk, with
    // that pairing only.
    expect(store.remember('gw-2', 5, 'wss://other.example/ws', fresh.publicKey)).toBe(true)
    expect(store.info()).toEqual(fresh)
    expect(store.standing('gw-1', PAIRED_AT)).toBe('not_paired')
    expect(store.standing('gw-2', 'wss://other.example/ws')).toBe('paired')
    const sealed = fakeStorage().decryptString(readFileSync(file))
    expect(Object.keys(JSON.parse(sealed).gateways)).toEqual(['gw-2'])
    expect(sealed.match(/BEGIN PRIVATE KEY/g)).toHaveLength(1)
    expect(new DeviceKeyStore(file, fakeStorage()).info()).toEqual(fresh)

    // Without a keychain there is no new key, and nothing is lost.
    expect(new DeviceKeyStore(tmpFile(), fakeStorage('k1', false)).renew()).toBeNull()
  })

  it('drops a new key nobody paired once the stored key is paired again', () => {
    const file = tmpFile()
    const store = new DeviceKeyStore(file, fakeStorage())
    const old = store.info()!
    const fresh = store.renew()!
    // Another gateway pairs the stored key in the meantime.
    expect(store.remember('gw-1', 1, PAIRED_AT, old.publicKey)).toBe(true)
    expect(store.remember('gw-2', 1, 'wss://other.example/ws', fresh.publicKey)).toBe(false)
    expect(store.info()).toEqual(old)
    expect(store.standing('gw-1', PAIRED_AT)).toBe('paired')
  })

  it('keeps the old key when the new one cannot be written', () => {
    const file = tmpFile()
    let failing = false
    const real = fakeStorage()
    const storage: SafeStorageLike = {
      ...real,
      encryptString: (text) => {
        if (failing) throw new Error('keychain went away')
        return real.encryptString(text)
      },
    }
    const store = new DeviceKeyStore(file, storage)
    const old = store.info()!
    store.remember('gw-1', 2, PAIRED_AT)
    const before = readFileSync(file)
    const fresh = store.renew()!
    failing = true
    expect(store.remember('gw-2', 1, 'wss://other.example/ws', fresh.publicKey)).toBe(false)
    expect(readFileSync(file).equals(before)).toBe(true)
    expect(store.info()).toEqual(old)
    expect(store.standing('gw-1', PAIRED_AT)).toBe('paired')
  })

  it('remembers the highest epoch and reports a gateway that went back', () => {
    const file = tmpFile()
    const store = new DeviceKeyStore(file, fakeStorage())
    store.remember('gw-1', 2, PAIRED_AT)
    expect(store.noteEpoch('gw-1', 2)).toBeNull()
    expect(store.noteEpoch('gw-1', 5)).toBeNull()
    expect(new DeviceKeyStore(file, fakeStorage()).noteEpoch('gw-1', 4)).toBe(5)
    // Pairing again never lowers what was seen.
    store.remember('gw-1', 1, PAIRED_AT)
    expect(store.noteEpoch('gw-1', 4)).toBe(5)
    // Not paired, or not an epoch: nothing to say.
    expect(store.noteEpoch('gw-2', 1)).toBeNull()
    expect(store.noteEpoch('gw-1', 'x')).toBeNull()
    expect(store.noteEpoch('gw-1', -1)).toBeNull()
  })
})

describe('DeviceKeyStore.signRequest', () => {
  const statement = {
    gatewayId: 'gw-1',
    method: 'trading.dca.approve',
    paramsHash: 'ab'.repeat(32),
    secretsHash: 'cd'.repeat(32),
    nonce: 'nonce-1',
    expiresAt: 1_800_000_060_000,
  }
  const parts = { ...statement, url: PAIRED_AT }

  it('signs a statement it built itself, under the request context', () => {
    const store = new DeviceKeyStore(tmpFile(), fakeStorage())
    const info = store.info()!
    expect(store.signRequest(parts)).toBeNull() // not paired yet
    store.remember('gw-1', 0, PAIRED_AT)
    const signed = store.signRequest(parts)!
    expect(JSON.parse(signed.statement)).toEqual({ ...statement, deviceId: info.deviceId })
    const key = publicKeyOf(Buffer.from(info.publicKey, 'base64url'))
    const message = (context: string) =>
      Buffer.concat([Buffer.from(context, 'utf8'), Buffer.from(signed.statement, 'utf8')])
    const signature = Buffer.from(signed.signature, 'base64url')
    const check = (context: string) =>
      verify('sha256', message(context), { key, dsaEncoding: 'ieee-p1363' }, signature)
    expect(check('agentos/device-request/v1\0')).toBe(true)
    // Never readable as a connect proof.
    expect(check('agentos/device-connect/v1\0')).toBe(false)
  })

  it('refuses parts that are not a challenge of a paired gateway', () => {
    const store = new DeviceKeyStore(tmpFile(), fakeStorage())
    store.remember('gw-1', 0, PAIRED_AT)
    expect(store.signRequest({ ...parts, gatewayId: 'gw-2' })).toBeNull()
    // Paired at one address, asked to sign for another: nothing.
    expect(store.signRequest({ ...parts, url: 'wss://elsewhere.example/ws' })).toBeNull()
    expect(store.signRequest({ ...parts, url: '' })).toBeNull()
    expect(store.signRequest({ ...parts, paramsHash: 'xyz' })).toBeNull()
    expect(store.signRequest({ ...parts, secretsHash: '' })).toBeNull()
    expect(store.signRequest({ ...parts, nonce: 'a b' })).toBeNull()
    expect(store.signRequest({ ...parts, expiresAt: 1.5 })).toBeNull()
  })
})

describe('ConnectGate', () => {
  function gate(available = true, answers: boolean[] = [true]) {
    let now = 1_000
    const confirm = vi.fn(async () => answers.shift() ?? false)
    const subject = new ConnectGate({ available: () => available, confirm, now: () => now })
    return { subject, confirm, advance: (ms: number) => (now += ms) }
  }

  it('asks once, then lets the key sign for twelve hours', async () => {
    const { subject, confirm, advance } = gate(true, [true, true])
    expect(await subject.allow()).toBe(true)
    advance(CONNECT_CONFIRM_TTL_MS - 1)
    expect(await subject.allow()).toBe(true)
    expect(confirm).toHaveBeenCalledTimes(1)
    advance(1)
    expect(await subject.allow()).toBe(true)
    expect(confirm).toHaveBeenCalledTimes(2)
  })

  it('signs nothing after a dismissed or failed prompt, and asks again next time', async () => {
    const { subject, confirm } = gate(true, [false, true])
    expect(await subject.allow()).toBe(false)
    expect(await subject.allow()).toBe(true)
    expect(confirm).toHaveBeenCalledTimes(2)
  })

  it('treats a prompt that throws as not confirmed', async () => {
    const subject = new ConnectGate({
      available: () => true,
      confirm: () => Promise.reject(new Error('sheet failed')),
      now: () => 0,
    })
    expect(await subject.allow()).toBe(false)
  })

  it('shares one prompt between overlapping reconnects', async () => {
    const { subject, confirm } = gate(true, [true])
    expect(await Promise.all([subject.allow(), subject.allow()])).toEqual([true, true])
    expect(confirm).toHaveBeenCalledTimes(1)
  })

  it('does not ask on a Mac with no usable sensor', async () => {
    const { subject, confirm } = gate(false)
    expect(await subject.allow()).toBe(true)
    expect(confirm).not.toHaveBeenCalled()
  })
})
