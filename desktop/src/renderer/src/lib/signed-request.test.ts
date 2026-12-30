import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DeviceSignRequest, DeviceSignResult } from '@shared/device'
import { isTouchIdDeclined, useTouchIdPrompt } from '~/lib/biometric-gate'
import { desktopApi } from '~/lib/desktop-api'
import { NO_DEVICE_ACCESS, useDeviceAccess } from '~/stores/device-access'
import { secretsHash } from '@/lib/secrets-commitment'
import { deviceRequestSigner, signRequestParams, signsRequest } from './signed-request'

vi.mock('sonner', () => ({
  toast: { info: vi.fn(), error: vi.fn(), success: vi.fn(), warning: vi.fn() },
}))

const CHALLENGE = {
  gatewayId: 'gw-1',
  deviceId: 'dev-1',
  nonce: 'n-1',
  expiresAt: 1_800_000_060_000,
  statementVersion: 2,
}
const SIGNED: DeviceSignResult = { ok: true, statement: 'STATEMENT', signature: 'SIG' }
const SALT = /^[A-Za-z0-9_-]{43}$/
const salt = (text: string) =>
  Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0))

let signRequest: ReturnType<typeof vi.fn<(request: DeviceSignRequest) => Promise<DeviceSignResult>>>
let call: ReturnType<
  typeof vi.fn<(method: string, params: Record<string, unknown>) => Promise<unknown>>
>

beforeEach(() => {
  signRequest = vi.fn(async () => SIGNED)
  ;(desktopApi().device as { signRequest: unknown }).signRequest = signRequest
  call = vi.fn(async (method: string) => (method === 'devices.challenge' ? CHALLENGE : {}))
  useDeviceAccess.setState({ ...NO_DEVICE_ACCESS, required: true, proved: true, gatewayId: 'gw-1' })
})

afterEach(() => {
  useDeviceAccess.setState({ ...NO_DEVICE_ACCESS })
})

describe('signsRequest', () => {
  it('is for a paired connection and the methods its gateway wants signed', () => {
    expect(signsRequest('trading.orders.approve')).toBe(true)
    expect(signsRequest('wallet.export')).toBe(true)
    expect(signsRequest('learning.preferences.update')).toBe(true)
    expect(signsRequest('learning.preferences.list')).toBe(false)
    expect(signsRequest('trading.orders.reject')).toBe(false)
    expect(signsRequest('trading.swap')).toBe(false)
    useDeviceAccess.setState({ proved: false })
    expect(signsRequest('trading.orders.approve')).toBe(false)
  })
})

describe('signRequestParams', () => {
  it('takes a challenge, has main sign the exact params, and wraps them', async () => {
    const out = await signRequestParams(call, 'trading.dca.resume', { mandateId: 'dca_1' })
    expect(call.mock.calls).toEqual([['devices.challenge', { method: 'trading.dca.resume' }]])
    const sent = signRequest.mock.calls[0]![0]
    expect(sent).toEqual({
      gatewayId: 'gw-1',
      method: 'trading.dca.resume',
      paramsText: '{"mandateId":"dca_1"}',
      secretsHash: expect.stringMatching(/^[0-9a-f]{64}$/),
      nonce: 'n-1',
      expiresAt: CHALLENGE.expiresAt,
      canonical: null,
    })
    expect(out).toEqual({
      signed: {
        params: '{"mandateId":"dca_1"}',
        statement: 'STATEMENT',
        signature: 'SIG',
        secretsSalt: expect.stringMatching(SALT),
      },
    })
    // No secrets: main still signs a commitment to that.
    const { secretsSalt } = (out as { signed: { secretsSalt: string } }).signed
    expect(sent.secretsHash).toBe(await secretsHash(salt(secretsSalt), {}))
  })

  it('sends a password beside the signed params, never inside them', async () => {
    const out = await signRequestParams(call, 'wallet.export', {
      address: '0xAbC',
      format: 'privateKey',
      password: 'hunter2',
    })
    const sent = signRequest.mock.calls[0]![0]
    expect(sent.paramsText).toBe('{"address":"0xAbC","format":"privateKey"}')
    expect(JSON.stringify(sent)).not.toContain('hunter2')
    expect(out).toEqual({
      signed: {
        params: sent.paramsText,
        statement: 'STATEMENT',
        signature: 'SIG',
        secrets: { password: 'hunter2' },
        secretsSalt: expect.stringMatching(SALT),
      },
    })
    // Main gets the commitment to the password, under the salt sent beside it.
    const { secretsSalt } = (out as { signed: { secretsSalt: string } }).signed
    expect(sent.secretsHash).toBe(await secretsHash(salt(secretsSalt), { password: 'hunter2' }))
    expect(JSON.stringify(sent)).not.toContain(secretsSalt)
  })

  it('treats a secret left undefined as not given', async () => {
    const out = await signRequestParams(call, 'wallet.setup', {
      password: 'hunter2',
      keystorePassword: undefined,
    })
    const sent = signRequest.mock.calls[0]![0]
    expect(sent.paramsText).toBe('{}')
    const { signed } = out as { signed: { secrets: unknown; secretsSalt: string } }
    expect(signed.secrets).toEqual({ password: 'hunter2' })
    expect(sent.secretsHash).toBe(
      await secretsHash(salt(signed.secretsSalt), { password: 'hunter2' }),
    )
  })

  it.each([
    [undefined, 'update the gateway'],
    [1, 'update the gateway'],
    [3, 'update the app'],
  ])('signs nothing for a gateway of statement form %s', async (version, says) => {
    call.mockImplementation(async (method: string) =>
      method === 'devices.challenge' ? { ...CHALLENGE, statementVersion: version } : {},
    )
    await expect(signRequestParams(call, 'wallet.unlock', { password: 'pw' })).rejects.toThrow(says)
    expect(signRequest).not.toHaveBeenCalled()
  })

  it('signs an approval with the text the card showed, when the card held it', async () => {
    await signRequestParams(
      call,
      'trading.orders.approve',
      { orderId: 'o1', approvalDigest: 'AA11' },
      [null, { digest: 'bb22', canonical: 'OTHER' }, { digest: 'aa11', canonical: 'TERMS' }],
    )
    expect(call).toHaveBeenCalledTimes(1) // only the challenge: nothing was read again
    expect(signRequest.mock.calls[0]![0]).toMatchObject({
      paramsText: '{"orderId":"o1","approvalDigest":"aa11"}',
      canonical: 'TERMS',
    })
  })

  it('reads the terms again for a card that held only the digest', async () => {
    call.mockImplementation(async (method: string) => {
      if (method === 'trading.dca.get')
        return { mandate: { approval: { digest: 'aa11', canonical: 'TERMS' } } }
      return CHALLENGE
    })
    await signRequestParams(
      call,
      'trading.dca.approve',
      { mandateId: 'dca_1', approvalDigest: 'aa11' },
      [{ digest: 'aa11' }],
    )
    expect(call.mock.calls[0]).toEqual(['trading.dca.get', { mandateId: 'dca_1' }])
    expect(signRequest.mock.calls[0]![0]).toMatchObject({ canonical: 'TERMS' })
  })

  it('does not sign terms that changed after the card was drawn', async () => {
    call.mockImplementation(async (method: string) =>
      method === 'trading.trigger.get'
        ? { trigger: { approval: { digest: 'cc33', canonical: 'NEW TERMS' } } }
        : CHALLENGE,
    )
    await expect(
      signRequestParams(call, 'trading.trigger.approve', {
        triggerId: 't1',
        approvalDigest: 'aa11',
      }),
    ).rejects.toThrow(/changed on the gateway/)
    expect(signRequest).not.toHaveBeenCalled()
    expect(call).not.toHaveBeenCalledWith('devices.challenge', expect.anything())
  })

  it('takes the digest of a batch from the batch, which one approve releases whole', async () => {
    call.mockImplementation(async (method: string) => {
      if (method === 'trading.orders.get')
        return { order: { batchId: 'b1', approval: { digest: null } } }
      if (method === 'trading.orders.batch')
        return { approval: { digest: 'dd44', canonical: 'ALL LEGS' } }
      return CHALLENGE
    })
    await signRequestParams(call, 'trading.orders.approve', { orderId: 'o1' })
    expect(signRequest.mock.calls[0]![0]).toMatchObject({
      paramsText: '{"orderId":"o1","approvalDigest":"dd44"}',
      canonical: 'ALL LEGS',
    })
  })

  it('refuses an approval the gateway sends no terms for', async () => {
    call.mockImplementation(async (method: string) =>
      method === 'trading.bracket.get' ? { bracket: { approval: { digest: 'aa11' } } } : CHALLENGE,
    )
    await expect(
      signRequestParams(call, 'trading.bracket.approve', { bracketId: 'b1' }),
    ).rejects.toThrow(/did not send the terms/)
    expect(signRequest).not.toHaveBeenCalled()
  })

  it('signs the approval of a change by its own terms, and says what is asking', async () => {
    const terms = {
      ticketId: 't7',
      attempt: 1,
      commit: 'c'.repeat(40),
      approvalDigest: 'd'.repeat(64),
    }
    let asking: string | null = null
    signRequest.mockImplementation(async () => {
      asking = useTouchIdPrompt.getState().key
      return SIGNED
    })
    await signRequestParams(call, 'work.change.approve', terms)
    // Nothing is read again: what is signed is what was on the page.
    expect(call.mock.calls).toEqual([['devices.challenge', { method: 'work.change.approve' }]])
    expect(signRequest.mock.calls[0]![0]).toMatchObject({
      paramsText: JSON.stringify(terms),
      canonical: null,
    })
    expect(asking).toBe('ticket:t7')
    expect(useTouchIdPrompt.getState().key).toBeNull()
  })

  it('throws TouchIdDeclined for a dismissed sheet and says why for the rest', async () => {
    signRequest.mockResolvedValueOnce({ ok: false, reason: 'cancelled' })
    const declined = await signRequestParams(call, 'trading.dca.resume', { mandateId: 'd' }).catch(
      (e: unknown) => e,
    )
    expect(isTouchIdDeclined(declined)).toBe(true)
    signRequest.mockResolvedValueOnce({ ok: false, reason: 'mismatch' })
    await expect(signRequestParams(call, 'trading.dca.resume', { mandateId: 'd' })).rejects.toThrow(
      /changed on the gateway/,
    )
    signRequest.mockResolvedValueOnce({ ok: false, reason: 'not_paired' })
    await expect(signRequestParams(call, 'trading.dca.resume', { mandateId: 'd' })).rejects.toThrow(
      /not paired/,
    )
    signRequest.mockRejectedValueOnce(new Error('ipc gone'))
    await expect(signRequestParams(call, 'trading.dca.resume', { mandateId: 'd' })).rejects.toThrow(
      /could not sign/,
    )
  })
})

describe('deviceRequestSigner', () => {
  it('signs for a paired connection and leaves any other refusal alone', async () => {
    const direct = vi.fn(async () => CHALLENGE) as never
    await expect(
      deviceRequestSigner('devices.pair.mint', { label: 'phone' }, direct),
    ).resolves.toEqual({
      signed: {
        params: '{"label":"phone"}',
        statement: 'STATEMENT',
        signature: 'SIG',
        secretsSalt: expect.stringMatching(SALT),
      },
    })
    useDeviceAccess.setState({ proved: false })
    await expect(deviceRequestSigner('devices.pair.mint', {}, direct)).resolves.toBeNull()
  })
})
