import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useConnection } from '@/stores/connection'
import { NO_DEVICE_ACCESS, useDeviceAccess } from '~/stores/device-access'
import { normalizePairingCode, PairedDevicesCard, PairThisDeviceCard } from './DevicePairing'

const call = vi.fn<(method: string, params?: unknown) => Promise<unknown>>()
const reconnect = vi.fn()
let methods: readonly string[] | null = null
vi.mock('@/app/providers', () => ({
  useRpc: () => ({
    call,
    reconnect,
    currentUrl: 'wss://box.example/ws',
    get methods() {
      return methods
    },
  }),
}))

const info = vi.fn(async () => ({ deviceId: 'dev-1', publicKey: 'PUB' }))
const remember = vi.fn(async () => true)
vi.mock('~/lib/desktop-api', () => ({
  desktopApi: () => ({ device: { info, remember, signConnect: vi.fn() } }),
  isDesktop: () => true,
}))

function mount(node: ReactNode) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {node}
    </QueryClientProvider>,
  )
}

function coded(code: string, message: string): Error {
  return Object.assign(new Error(message), { code })
}

beforeEach(() => {
  call.mockReset()
  reconnect.mockReset()
  info.mockClear()
  remember.mockClear()
  methods = null
  useDeviceAccess.setState({ ...NO_DEVICE_ACCESS })
  useConnection.getState().setState('connected')
})

describe('normalizePairingCode', () => {
  it('takes a code however it was typed or pasted', () => {
    expect(normalizePairingCode('abcd-2345')).toBe('ABCD2345')
    expect(normalizePairingCode('  AB CD 23 45\n')).toBe('ABCD2345')
    expect(normalizePairingCode('')).toBe('')
  })
})

describe('PairThisDeviceCard', () => {
  it('shows nothing for a gateway that asks for no device', () => {
    const { container } = mount(<PairThisDeviceCard />)
    expect(container).toBeEmptyDOMElement()
  })

  it('spends a typed code with this Mac’s key and reconnects', async () => {
    useDeviceAccess.setState({ required: true, enroll: true, gatewayId: 'gw-1' })
    call.mockResolvedValue({ deviceId: 'dev-1', gatewayId: 'gw-1', epoch: 2 })
    mount(<PairThisDeviceCard />)
    const submit = screen.getByTestId('device-pair-submit')
    expect(submit).toBeDisabled()
    fireEvent.change(screen.getByTestId('device-pair-code'), { target: { value: 'abcd-2345' } })
    expect(submit).not.toBeDisabled()
    fireEvent.click(submit)
    await waitFor(() => expect(reconnect).toHaveBeenCalledWith({ force: true }))
    expect(call).toHaveBeenCalledWith('devices.enroll.complete', {
      code: 'ABCD2345',
      pubkey: 'PUB',
      keyFormat: 'p256-raw',
      label: 'AgentOS desktop',
    })
    expect(remember).toHaveBeenCalledWith('gw-1', 2, 'wss://box.example/ws')
  })

  it('says what the gateway refused and keeps the form', async () => {
    useDeviceAccess.setState({ required: true, enroll: true, gatewayId: 'gw-1' })
    call.mockRejectedValue(coded('devices.code_invalid', 'That pairing code is wrong'))
    mount(<PairThisDeviceCard />)
    fireEvent.change(screen.getByTestId('device-pair-code'), { target: { value: 'ABCD2345' } })
    fireEvent.click(screen.getByTestId('device-pair-submit'))
    expect(await screen.findByTestId('device-pair-error')).toHaveTextContent(
      'That pairing code is wrong',
    )
    expect(remember).not.toHaveBeenCalled()
    expect(reconnect).not.toHaveBeenCalled()
  })

  it('asks for Touch ID again, not for a code, when this Mac is paired and was not confirmed', () => {
    useDeviceAccess.setState({
      required: true,
      enroll: true,
      hold: 'not_confirmed',
      gatewayId: 'gw-1',
    })
    mount(<PairThisDeviceCard />)
    expect(screen.queryByTestId('device-pair-code')).toBeNull()
    expect(screen.getByRole('heading', { name: 'Touch ID was not confirmed' })).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('device-confirm-retry'))
    expect(reconnect).toHaveBeenCalledWith({ force: true })
    expect(call).not.toHaveBeenCalled()
  })

  it('says why a paired Mac is asked for a code again', async () => {
    useDeviceAccess.setState({ required: true, enroll: true, hold: 'rejected', gatewayId: 'gw-1' })
    const view = mount(<PairThisDeviceCard />)
    expect(screen.getByTestId('device-hold-rejected')).toHaveTextContent('revoked')
    expect(screen.getByTestId('device-pair-code')).toBeInTheDocument()
    view.unmount()

    useDeviceAccess.setState({ hold: 'host_mismatch' })
    mount(<PairThisDeviceCard />)
    expect(screen.getByTestId('device-hold-host_mismatch')).toHaveTextContent('another address')
    // Pairing the same key again is refused by the gateway, code unspent.
    call.mockRejectedValue(coded('devices.already_paired', 'already paired'))
    fireEvent.change(screen.getByTestId('device-pair-code'), { target: { value: 'ABCD2345' } })
    fireEvent.click(screen.getByTestId('device-pair-submit'))
    expect(await screen.findByTestId('device-pair-error')).toHaveTextContent(
      'Revoke it on the gateway’s machine first',
    )
  })

  it('refuses to remember a gateway other than the one it was connecting to', async () => {
    useDeviceAccess.setState({
      required: true,
      enroll: true,
      hold: 'not_paired',
      gatewayId: 'gw-1',
    })
    call.mockResolvedValue({ deviceId: 'dev-1', gatewayId: 'gw-evil', epoch: 0 })
    mount(<PairThisDeviceCard />)
    fireEvent.change(screen.getByTestId('device-pair-code'), { target: { value: 'ABCD2345' } })
    fireEvent.click(screen.getByTestId('device-pair-submit'))
    expect(await screen.findByTestId('device-pair-error')).toHaveTextContent(
      'not the one this connection was opened to',
    )
    expect(remember).not.toHaveBeenCalled()
  })

  it('says it is paired, and warns when the gateway’s list went back in time', () => {
    useDeviceAccess.setState({ required: true, proved: true, gatewayId: 'gw-1' })
    const view = mount(<PairThisDeviceCard />)
    expect(screen.getByRole('heading', { name: 'Paired with this gateway' })).toBeInTheDocument()
    expect(screen.queryByTestId('device-rolled-back')).toBeNull()
    view.unmount()
    useDeviceAccess.setState({ rolledBackFrom: 7 })
    mount(<PairThisDeviceCard />)
    expect(screen.getByTestId('device-rolled-back')).toHaveTextContent('epoch 7')
  })
})

describe('PairedDevicesCard', () => {
  const devices = [
    { deviceId: 'aaaa', label: 'Studio Mac', createdAt: 2, lastUsedAt: 5, current: true },
    { deviceId: 'bbbb', label: 'Old laptop', createdAt: 1, lastUsedAt: null, current: false },
  ]

  it('shows nothing offline, while waiting to be paired, or on a gateway without devices', () => {
    useConnection.getState().setState('disconnected')
    expect(mount(<PairedDevicesCard />).container).toBeEmptyDOMElement()
    useConnection.getState().setState('connected')
    useDeviceAccess.setState({ required: true, enroll: true })
    expect(mount(<PairedDevicesCard />).container).toBeEmptyDOMElement()
    useDeviceAccess.setState({ ...NO_DEVICE_ACCESS })
    methods = ['flows.list']
    expect(mount(<PairedDevicesCard />).container).toBeEmptyDOMElement()
    expect(call).not.toHaveBeenCalled()
  })

  it('lists devices and revokes one on the second click', async () => {
    call.mockImplementation(async (method) =>
      method === 'devices.list' ? { devices, state: 'verified', epoch: 1 } : { revoked: 'bbbb' },
    )
    mount(<PairedDevicesCard />)
    expect(await screen.findByText('Studio Mac')).toBeInTheDocument()
    expect(screen.getByText('This connection')).toBeInTheDocument()
    const revoke = screen.getByTestId('device-revoke-bbbb')
    fireEvent.click(revoke)
    expect(call).not.toHaveBeenCalledWith('devices.revoke', expect.anything())
    expect(revoke).toHaveTextContent('Revoke Old laptop?')
    fireEvent.click(revoke)
    await waitFor(() => expect(call).toHaveBeenCalledWith('devices.revoke', { deviceId: 'bbbb' }))
  })

  it('lists and changes nothing from a connection a paired device signed', async () => {
    // The gateway refuses a device both calls until requests are signed:
    // no button that can only fail.
    useDeviceAccess.setState({ required: true, proved: true, gatewayId: 'gw-1' })
    call.mockResolvedValue({ devices, state: 'verified', epoch: 1 })
    mount(<PairedDevicesCard />)
    expect(await screen.findByText('Old laptop')).toBeInTheDocument()
    expect(screen.getByTestId('device-list-on-gateway')).toBeInTheDocument()
    expect(screen.queryByTestId('device-mint')).toBeNull()
    expect(screen.queryByTestId('device-revoke-bbbb')).toBeNull()
  })

  it('shows a pairing code, asking for the vault password only when the gateway wants it', async () => {
    call.mockImplementation(async (method, params) => {
      if (method === 'devices.list') return { devices: [], state: 'verified' }
      if (!(params as { password?: string }).password) {
        throw coded('devices.password_required', 'The vault password is needed')
      }
      return { code: 'ABCD2345', expiresInMs: 120000 }
    })
    mount(<PairedDevicesCard />)
    expect(await screen.findByText('No device is paired with this gateway.')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('device-mint'))
    const field = await screen.findByTestId('device-mint-password')
    expect(screen.getByTestId('device-mint')).toBeDisabled()
    fireEvent.change(field, { target: { value: 'hunter2' } })
    fireEvent.click(screen.getByTestId('device-mint'))
    expect(await screen.findByTestId('device-mint-code')).toHaveTextContent('ABCD-2345')
    expect(call).toHaveBeenLastCalledWith('devices.pair.mint', { password: 'hunter2' })
    // The password does not stay in the field once it was used.
    expect(screen.queryByTestId('device-mint-password')).toBeNull()
  })

  it('says so when the gateway’s list failed its integrity check', async () => {
    call.mockResolvedValue({ devices: [], state: 'tampered' })
    mount(<PairedDevicesCard />)
    expect(await screen.findByText(/failed its integrity check/)).toBeInTheDocument()
  })
})
