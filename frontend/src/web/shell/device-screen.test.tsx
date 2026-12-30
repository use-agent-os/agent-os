import '@/test/web'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as webauthn from '@/lib/device-webauthn'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { useIntegrityAlerts } from '@/lib/integrity-alerts'
import { DeviceAuthError } from '@/lib/device-webauthn'
import { renderShell, resetShellState, shellRpc } from '@/test/web-shell'

// The screen a gateway that requires paired devices shows a browser it let
// in only to pair (docs/remote-access.md#paired-devices).

const PREPARED = { challenge: 'AQID', rpId: 'box.example', expiresAt: 9e15 }

beforeEach(() => {
  resetShellState()
  vi.spyOn(webauthn, 'passkeysSupported').mockReturnValue(true)
  vi.spyOn(webauthn, 'prepareChallenge').mockResolvedValue(PREPARED)
  useDeviceGate.setState({ required: true, enroll: true, sessionNotSent: false })
})
afterEach(() => {
  vi.restoreAllMocks()
  useDeviceGate.setState({ ...NO_DEVICE_GATE })
})

describe('paired-device screen', () => {
  it('replaces the workspace and asks nothing of the gateway behind it', async () => {
    const rpc = shellRpc()
    renderShell('/home', rpc)
    expect(
      await screen.findByRole('heading', { name: 'Confirm this is your device' }),
    ).toBeInTheDocument()
    expect(screen.queryByRole('navigation', { name: 'Main navigation' })).not.toBeInTheDocument()
    expect(rpc.callsTo('sessions.list')).toEqual([])
  })

  it('says why a paired browser was cut off, when the list of devices was altered', async () => {
    const { unmount } = renderShell('/home', shellRpc())
    await screen.findByRole('heading', { name: 'Confirm this is your device' })
    expect(screen.queryByText(/stopped accepting paired devices/)).toBeNull()
    unmount()
    useIntegrityAlerts.setState({ alerts: [{ kind: 'devices', id: 'devices.json' }] })
    renderShell('/home', shellRpc())
    expect(await screen.findByText(/stopped accepting paired devices/)).toBeInTheDocument()
  })

  it('signs in with the challenge fetched before the tap, then reconnects', async () => {
    const rpc = shellRpc()
    const reconnect = vi.fn()
    ;(rpc as unknown as { reconnect: unknown }).reconnect = reconnect
    const signIn = vi.spyOn(webauthn, 'signInWithPasskey').mockResolvedValue({ deviceId: 'd' })
    renderShell('/home', rpc)
    const button = await screen.findByRole('button', { name: 'Sign in with passkey' })
    await waitFor(() => expect(button).toBeEnabled())
    await userEvent.click(button)
    expect(signIn).toHaveBeenCalledWith(PREPARED)
    await waitFor(() => expect(reconnect).toHaveBeenCalledWith({ force: true }))
  })

  it('lets a dismissed prompt be tapped again with a fresh challenge', async () => {
    const prepare = vi.spyOn(webauthn, 'prepareChallenge')
    const fresh = { ...PREPARED, challenge: 'BAUG' }
    prepare.mockResolvedValueOnce(PREPARED).mockResolvedValue(fresh)
    const signIn = vi
      .spyOn(webauthn, 'signInWithPasskey')
      .mockRejectedValueOnce(new DeviceAuthError('cancelled'))
      .mockResolvedValueOnce({ deviceId: 'd' })
    const rpc = shellRpc()
    ;(rpc as unknown as { reconnect: unknown }).reconnect = vi.fn()
    renderShell('/home', rpc)
    const button = await screen.findByRole('button', { name: 'Sign in with passkey' })
    await waitFor(() => expect(button).toBeEnabled())
    await userEvent.click(button)
    expect(await screen.findByRole('alert')).toHaveTextContent('The passkey prompt was dismissed')
    await waitFor(() => expect(button).toBeEnabled())
    await userEvent.click(button)
    expect(signIn).toHaveBeenLastCalledWith(fresh)
  })

  it('pairs with a code, then asks for the sign-in', async () => {
    const pair = vi
      .spyOn(webauthn, 'pairPasskey')
      .mockResolvedValue({ deviceId: 'd', label: 'Phone' })
    renderShell('/home')
    await userEvent.click(await screen.findByRole('button', { name: 'Pair it with a code' }))
    expect(screen.getByRole('heading', { name: 'Pair this browser' })).toBeInTheDocument()
    const submit = screen.getByRole('button', { name: 'Create passkey and pair' })
    expect(submit).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Pairing code'), 'abcd-efgh')
    expect(screen.getByLabelText('Pairing code')).toHaveValue('ABCD-EFGH')
    await waitFor(() => expect(submit).toBeEnabled())
    await userEvent.click(submit)
    expect(pair).toHaveBeenCalledWith(PREPARED, 'ABCDEFGH', 'My browser')
    expect(await screen.findByRole('status')).toHaveTextContent('Paired. Sign in')
    expect(screen.getByRole('button', { name: 'Sign in with passkey' })).toBeInTheDocument()
  })

  it('says so when the session did not travel with the connection', async () => {
    useDeviceGate.setState({ sessionNotSent: true })
    renderShell('/home')
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'did not send the device session with the connection',
    )
  })

  it('says a gateway with no public address cannot pair a browser', async () => {
    vi.spyOn(webauthn, 'prepareChallenge').mockRejectedValue(new DeviceAuthError('unavailable'))
    renderShell('/home')
    expect(await screen.findByRole('alert')).toHaveTextContent('public_origin')
    expect(screen.getByRole('button', { name: 'Sign in with passkey' })).toBeDisabled()
  })

  it('says a browser without passkeys cannot sign in', async () => {
    vi.spyOn(webauthn, 'passkeysSupported').mockReturnValue(false)
    renderShell('/home')
    expect(await screen.findByRole('alert')).toHaveTextContent('cannot use a passkey here')
  })
})
