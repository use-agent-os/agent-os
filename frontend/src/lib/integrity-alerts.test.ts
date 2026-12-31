import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import {
  bindIntegrityAlerts,
  dismissIssue,
  INTEGRITY_ALERTS_KEY,
  useIntegrityAlerts,
} from './integrity-alerts'
import { deriveRuntimeIssues, useDismissedIssues, type RuntimeIssue } from './runtime-issues'
import { normalizeDoctor, useRuntimeSignals } from './runtime-signals'

const EVENT = 'trading.integrity.alert'
const HERE = 'ws://127.0.0.1:18791/ws'

/** The frame as `trading/service.py` and `gateway/devices.py` send it. */
const frame = (kind: string, id: string) => ({
  kind,
  id,
  verdict: 'mismatch',
  wallet: kind === 'devices' ? null : '0xabc0000000000000000000000000000000000001',
  message: `<img src=x onerror=alert(1)> ${id} was changed`,
})
const devices = frame('devices', 'wallets/devices.json')

let rpc: FakeRpc
let unbind: () => void

const alerts = () => useIntegrityAlerts.getState().alerts
const issues = (rpcState: 'connected' | 'disconnected' = 'connected'): RuntimeIssue[] =>
  deriveRuntimeIssues({
    rpcState,
    signals: { ...useRuntimeSignals.getState(), everConnected: true },
    integrity: alerts(),
  })
const actions = (issue: RuntimeIssue | undefined) => issue?.actions.map((a) => a.kind)
const settled = () => new Promise((resolve) => setTimeout(resolve))

function open(url = HERE): void {
  rpc.currentUrl = url
  rpc.emit('_hello', {})
}
/** The page again: nothing in memory, the same storage. */
function reload(): void {
  unbind()
  useIntegrityAlerts.setState({ gateway: '', alerts: [] })
  unbind = bindIntegrityAlerts(rpc)
}

beforeEach(() => {
  localStorage.clear()
  useIntegrityAlerts.setState({ gateway: '', alerts: [] })
  useDismissedIssues.getState().restoreAll()
  useRuntimeSignals.getState().reset()
  rpc = new FakeRpc().handle('devices.list', { devices: [], state: 'tampered' })
  unbind = bindIntegrityAlerts(rpc)
  open()
})
afterEach(() => {
  unbind()
  vi.restoreAllMocks()
})

describe('what an alert says', () => {
  it.each([
    ['order', 'ord_1a2b', /^An order failed/, ['open_trading', 'dismiss']],
    ['mandate', 'dca_1a2b3c4d', /^A DCA plan failed/, ['open_trading', 'dismiss']],
    ['trigger', 'trg_1a2b', /^A price trigger failed/, ['open_trading', 'dismiss']],
  ])('%s: names it, and leads to Trading', (kind, id, title, offered) => {
    rpc.emit(EVENT, frame(kind, id))
    const [issue, ...rest] = issues()
    expect(rest).toEqual([])
    expect(issue).toMatchObject({ kind: 'integrity', severity: 'error' })
    expect(issue!.title).toMatch(title)
    expect(issue!.detail).toContain(id)
    expect(actions(issue)).toEqual(offered)
  })

  it('devices: leads to the settings that list them, and cannot be dismissed', async () => {
    rpc.emit(EVENT, devices)
    await settled()
    const [issue] = issues()
    expect(issue!.title).toMatch(/paired devices/)
    expect(issue!.detail).toContain('agentos devices reset')
    expect(issue!.actions).toMatchObject([{ kind: 'open_settings', settings: 'connection' }])
    expect(issue!.actions).toHaveLength(1)
  })

  it.each([
    ['a kind it does not know', frame('wallet_policy', 'p1')],
    ['a name every object has', frame('constructor', 'p1')],
    ['no kind', {}],
    ['nothing', undefined],
  ])('%s: a general text, never the frame’s own', (_name, payload) => {
    rpc.emit(EVENT, payload)
    const [issue] = issues()
    expect(issue!.title).toBe('Something failed the gateway’s integrity check')
    expect(JSON.stringify(issue)).not.toMatch(/wallet_policy|constructor|undefined/)
    expect(actions(issue)).toEqual(['dismiss'])
  })

  it('shows neither the message nor the wallet, nor an id that is not a plain one', () => {
    rpc.emit(EVENT, frame('order', '<b>ord</b> 1'))
    const said = JSON.stringify(issues())
    expect(said).not.toMatch(/<|0xabc|was changed|\{id\}/)
    expect(localStorage.getItem(INTEGRITY_ALERTS_KEY)).not.toMatch(/<|0xabc/)
  })

  it('is still said once the connection is gone', () => {
    rpc.emit(EVENT, devices)
    expect(issues('disconnected').map((i) => i.kind)).toContain('integrity')
  })
})

describe('how long an alert stays', () => {
  it('the same one again does not add a second', () => {
    rpc.emit(EVENT, devices)
    rpc.emit(EVENT, frame('order', 'ord_1'))
    open()
    rpc.emit(EVENT, devices)
    expect(alerts().map((a) => a.kind)).toEqual(['devices', 'order'])
  })

  it('an order stays through a reload, until it is dismissed', () => {
    rpc.emit(EVENT, frame('order', 'ord_1'))
    rpc.emit(EVENT, frame('order', 'ord_2'))
    reload()
    expect(alerts()).toEqual([])
    open()
    expect(alerts().map((a) => a.id)).toEqual(['ord_2', 'ord_1'])
    dismissIssue(issues()[0]!)
    reload()
    open()
    expect(alerts().map((a) => a.id)).toEqual(['ord_1'])
  })

  it('a dismissed one shows again when the same thing fails again', () => {
    rpc.emit(EVENT, frame('mandate', 'dca_1'))
    dismissIssue(issues()[0]!)
    expect(issues()).toEqual([])
    rpc.emit(EVENT, frame('mandate', 'dca_1'))
    expect(issues()).toHaveLength(1)
    expect(useDismissedIssues.getState().ids).toEqual([])
  })

  it('any other issue is dismissed as before, for this session', () => {
    dismissIssue({ id: 'issue:safe_mode', kind: 'safe_mode' } as RuntimeIssue)
    expect(useDismissedIssues.getState().ids).toEqual(['issue:safe_mode'])
  })

  it('belongs to the gateway that raised it', () => {
    rpc.emit(EVENT, frame('order', 'ord_1'))
    open('ws://other:18791/ws')
    expect(alerts()).toEqual([])
    open()
    expect(alerts()).toHaveLength(1)
  })

  it('keeps the token of an address out of storage', () => {
    open(`${HERE}?token=hunter2`)
    rpc.emit(EVENT, frame('order', 'ord_1'))
    expect(localStorage.getItem(INTEGRITY_ALERTS_KEY)).not.toContain('hunter2')
  })

  it('follows a dismissal in another tab', () => {
    rpc.emit(EVENT, frame('order', 'ord_1'))
    localStorage.setItem(INTEGRITY_ALERTS_KEY, '{}')
    window.dispatchEvent(new StorageEvent('storage', { key: INTEGRITY_ALERTS_KEY }))
    expect(alerts()).toEqual([])
  })

  it('holds for the page when storage is unusable', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('full')
    })
    rpc.emit(EVENT, frame('order', 'ord_1'))
    open()
    expect(alerts()).toHaveLength(1)
    localStorage.clear()
    vi.restoreAllMocks()
    localStorage.setItem(INTEGRITY_ALERTS_KEY, 'not json')
    reload()
    open()
    expect(alerts()).toEqual([])
  })
})

describe('paired devices are read again', () => {
  it('asks nothing while no such alert is listed', () => {
    rpc.emit(EVENT, frame('order', 'ord_1'))
    open()
    expect(rpc.callsTo('devices.list')).toEqual([])
  })

  it.each(['tampered', 'provisional', undefined])('stays while the list is %s', async (state) => {
    rpc.handle('devices.list', { devices: [], state })
    rpc.emit(EVENT, devices)
    open()
    await settled()
    expect(actions(issues()[0])).toEqual(['open_settings'])
  })

  it('goes once the list is verified on the next connection', async () => {
    rpc.emit(EVENT, devices)
    await settled()
    rpc.handle('devices.list', { devices: [], state: 'verified' })
    open()
    await settled()
    expect(alerts()).toEqual([])
    expect(localStorage.getItem(INTEGRITY_ALERTS_KEY)).toBe('{}')
  })

  it('goes with a re-read of the doctor report (Re-check) too', async () => {
    rpc.emit(EVENT, devices)
    await settled()
    rpc.handle('devices.list', { devices: [], state: 'verified' })
    useRuntimeSignals.setState({ doctor: normalizeDoctor({}, 2) })
    await settled()
    expect(alerts()).toEqual([])
  })

  it('an answer from before a new alert does not take it off', async () => {
    let answer: (value: unknown) => void = () => {}
    rpc.emit(EVENT, devices)
    await settled()
    rpc.handle('devices.list', () => new Promise((resolve) => (answer = resolve)))
    open()
    const early = answer
    rpc.emit(EVENT, devices)
    early({ state: 'verified' })
    await settled()
    expect(alerts()).toHaveLength(1)
  })

  it('can be dismissed only where the gateway refuses the read', async () => {
    rpc.handle('devices.list', () => {
      throw Object.assign(new Error('for the owner'), { code: 'devices.operator_required' })
    })
    rpc.emit(EVENT, devices)
    await settled()
    expect(actions(issues()[0])).toEqual(['open_settings', 'dismiss'])
    // A dropped socket says nothing about it.
    rpc.handle('devices.list', () => {
      throw new Error('Connection closed')
    })
    rpc.emit(EVENT, devices)
    await settled()
    expect(actions(issues()[0])).toEqual(['open_settings'])
  })
})
