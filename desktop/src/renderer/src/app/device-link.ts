import { expectDeviceSession, storeDeviceSession, storeToken } from '@/lib/credentials'
import type { HandshakeAuthProvider, WsRpcClient } from '@/lib/ws-rpc'
import type { DeviceConnectRefusal } from '@shared/device'
import type { DesktopApi } from '@shared/ipc'
import { useSettings } from '~/stores/settings'
import { desktopApi } from '~/lib/desktop-api'
import { deviceRequestSigner } from '~/lib/signed-request'
import { type DeviceHold, NO_DEVICE_ACCESS, useDeviceAccess } from '~/stores/device-access'

/** A device session lasts 12 h idle; a long-lived connection takes a new one well inside that. */
const SESSION_REFRESH_MS = 6 * 60 * 60 * 1000

/** `auth.devices` of a hello frame, or null when the gateway does not ask for a device. */
export function helloDevices(hello: unknown): { epoch: number | null; enroll: boolean } | null {
  const devices = (hello as { auth?: { devices?: unknown } } | null)?.auth?.devices
  if (!devices || typeof devices !== 'object') return null
  const { mode, epoch, enroll } = devices as { mode?: unknown; epoch?: unknown; enroll?: unknown }
  if (mode !== 'required') return null
  return {
    epoch: typeof epoch === 'number' && Number.isSafeInteger(epoch) ? epoch : null,
    enroll: enroll === true,
  }
}

/**
 * The device bridge, or null under a preload older than this renderer (dev
 * reload, mid-update): that is a connection without a device, not a crash.
 */
export function deviceBridge(): DesktopApi['device'] | null {
  const bridge = (desktopApi() as Partial<DesktopApi>).device
  return bridge && typeof bridge.signConnect === 'function' ? bridge : null
}

/**
 * Tie this Mac's device key to the gateway connection.
 *
 * A gateway that asks for paired devices names itself in the connect
 * challenge; main signs that challenge when the key is paired with it (the
 * private key never reaches this process) and the signature rides in the
 * handshake as `auth.device`. After a hello the key signed, the client takes
 * a device session for the plain HTTP routes, which cannot answer a
 * challenge, and checks the gateway's epoch against the highest it has seen.
 *
 * Returns the undo.
 */
export function bindDeviceLink(rpc: WsRpcClient): () => void {
  // What the last challenge was answered with; the hello that follows reads it.
  let challenged: {
    gatewayId: string | null
    proved: boolean
    reason: DeviceConnectRefusal | null
  } = { gatewayId: null, proved: false, reason: null }
  let refresh: ReturnType<typeof setInterval> | null = null
  // Bumped on every hello and every drop: a late answer for an earlier
  // connection is dropped instead of becoming this one's session.
  let generation = 0

  const provider: HandshakeAuthProvider = async ({ nonce, gatewayId, url, gatewayRetry }) => {
    challenged = { gatewayId, proved: false, reason: null }
    const bridge = deviceBridge()
    if (!bridge || !nonce || !gatewayId) return null
    const configured = useSettings.getState().settings.gateway.token
    if (configured?.startsWith('pair:')) return null
    const answer = await (
      gatewayRetry
        ? bridge.signConnect(gatewayId, nonce, url, undefined, true)
        : configured?.startsWith('dt1_')
          ? bridge.signConnect(gatewayId, nonce, url, configured)
          : bridge.signConnect(gatewayId, nonce, url)
    ).catch(() => null)
    if (!answer?.proof) {
      challenged = { gatewayId, proved: false, reason: answer?.reason ?? 'failed' }
      return null
    }
    challenged = { gatewayId, proved: true, reason: null }
    // HTTP requests made from here on wait for the session this handshake
    // will bring (the first approvals backfill starts as the socket opens).
    expectDeviceSession()
    const { token, ...device } = answer.proof
    if (token) storeToken(token)
    return { device, ...(token ? { token } : {}) }
  }

  const stopRefresh = () => {
    if (refresh) clearInterval(refresh)
    refresh = null
  }

  const takeSession = async (mine: number) => {
    try {
      const res = await rpc.call<{ session?: unknown }>('devices.session.create', {})
      if (mine !== generation) return
      storeDeviceSession(typeof res?.session === 'string' ? res.session : null)
    } catch {
      // Refused or dropped: the HTTP routes answer DEVICE_REQUIRED, the socket still works.
      if (mine === generation) storeDeviceSession(null)
    }
  }

  const onHello = (hello: unknown) => {
    const mine = ++generation
    stopRefresh()
    const devices = helloDevices(hello)
    if (!devices) {
      storeDeviceSession(null)
      useDeviceAccess.setState({ ...NO_DEVICE_ACCESS, gatewayId: challenged.gatewayId })
      return
    }
    const { gatewayId } = challenged
    // The gateway decides: a signature it did not accept leaves the
    // connection waiting to be paired, whatever this side sent.
    const proved = challenged.proved && !devices.enroll
    const hold: DeviceHold | null = !devices.enroll
      ? null
      : challenged.proved
        ? 'rejected'
        : (challenged.reason ?? 'not_paired')
    useDeviceAccess.setState({
      required: true,
      enroll: devices.enroll,
      hold,
      proved,
      gatewayId,
      rolledBackFrom: null,
    })
    if (!proved || !gatewayId) {
      // No session is coming: whoever waited for one goes on without.
      storeDeviceSession(null)
      return
    }
    const bridge = deviceBridge()
    if (bridge && devices.epoch !== null) {
      const auth = (
        hello as {
          auth?: { device_token?: unknown; devices?: { via?: string; deviceId?: string } }
        }
      ).auth
      const issued = auth?.device_token
      const url = rpc.currentUrl
      const epoch = devices.epoch
      if (
        typeof issued === 'string' &&
        /^dt1_[a-f0-9]{64}$/.test(issued) &&
        auth?.devices?.via === 'device'
      ) {
        storeToken(issued)
        void bridge
          .info()
          .then(async (info) => {
            if (!info || info.deviceId !== auth.devices?.deviceId || mine !== generation) return
            if (!(await bridge.remember(gatewayId, epoch, url, info.publicKey, issued))) return
            const settings = useSettings.getState()
            if (
              mine === generation &&
              settings.settings.gateway.mode === 'external' &&
              settings.settings.gateway.token
            ) {
              await settings.update({ gateway: { token: null } })
            }
          })
          .catch(() => undefined)
      }
      void bridge
        .noteEpoch(gatewayId, devices.epoch)
        .catch(() => null)
        .then((seen) => {
          if (mine === generation && seen !== null) {
            useDeviceAccess.setState({ rolledBackFrom: seen })
          }
        })
    }
    void takeSession(mine)
    refresh = setInterval(() => void takeSession(mine), SESSION_REFRESH_MS)
  }

  const onState = (state: unknown) => {
    if (state !== 'disconnected') return
    generation += 1
    stopRefresh()
    storeDeviceSession(null)
    useDeviceAccess.setState({ ...NO_DEVICE_ACCESS })
  }

  rpc.setHandshakeAuth(provider)
  // What the gateway refuses unsigned from a device is signed in main and sent again.
  rpc.setRequestSigner(deviceRequestSigner)
  const offHello = rpc.on('_hello', onHello)
  const offState = rpc.on('_state', onState)
  return () => {
    generation += 1
    offHello()
    offState()
    stopRefresh()
    rpc.setHandshakeAuth(null)
    rpc.setRequestSigner(null)
    storeDeviceSession(null)
    useDeviceAccess.setState({ ...NO_DEVICE_ACCESS })
  }
}

function rpcErrorCode(err: unknown): string {
  const code = (err as { code?: unknown } | null)?.code
  return typeof code === 'string' ? code : ''
}

/**
 * Spend a pairing code: this Mac's key becomes one of the gateway's paired
 * devices, and the connection is made again so the key can sign it. Throws
 * what the gateway answered (`devices.code_invalid`, `devices.vault_locked`…).
 *
 * A key the gateway revoked is never paired again, and the gateway says so
 * without spending the code: the main process makes a new key, which it
 * keeps in memory, and the code is tried once more with it. Only when the
 * gateway has paired that key is it written in the old one's place
 * (`remember` names the key that was paired); a second try that fails
 * leaves this Mac's key and its other pairings as they were. The gateway
 * that answers has to be the one whose challenge this connection was opened
 * on, or nothing is remembered.
 */
export async function pairThisDevice(rpc: WsRpcClient, code: string, label: string): Promise<void> {
  const bridge = deviceBridge()
  let info = bridge ? await bridge.info() : null
  if (!bridge || !info) throw new Error('NO_DEVICE_KEY')
  const url = rpc.currentUrl
  const enroll = (publicKey: string) =>
    rpc.call<{ gatewayId?: unknown; epoch?: unknown; device_token?: unknown }>(
      'devices.enroll.complete',
      {
        code,
        pubkey: publicKey,
        keyFormat: 'p256-raw',
        ...(label.trim() ? { label: label.trim() } : {}),
      },
    )
  let res: { gatewayId?: unknown; epoch?: unknown; device_token?: unknown }
  try {
    res = await enroll(info.publicKey)
  } catch (err) {
    if (rpcErrorCode(err) !== 'devices.key_revoked') throw err
    info = typeof bridge.renew === 'function' ? await bridge.renew() : null
    if (!info) throw new Error('NO_DEVICE_KEY')
    res = await enroll(info.publicKey)
  }
  const gatewayId = typeof res?.gatewayId === 'string' ? res.gatewayId : ''
  const epoch = typeof res?.epoch === 'number' ? res.epoch : 0
  const challenged = useDeviceAccess.getState().gatewayId
  if (!gatewayId || !challenged || gatewayId !== challenged) throw new Error('GATEWAY_MISMATCH')
  const remembered =
    typeof res.device_token === 'string'
      ? await bridge.remember(gatewayId, epoch, url, info.publicKey, res.device_token)
      : await bridge.remember(gatewayId, epoch, url, info.publicKey)
  if (!remembered) {
    throw new Error('NOT_REMEMBERED')
  }
  const settings = useSettings.getState()
  if (
    res.device_token &&
    settings.settings.gateway.mode === 'external' &&
    settings.settings.gateway.token?.startsWith('pair:')
  ) {
    await settings.update({ gateway: { token: null } })
    return // GatewayProviders reconnects when the bootstrap credential is cleared.
  }
  rpc.reconnect({ force: true })
}
