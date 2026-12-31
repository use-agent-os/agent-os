import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY, type GatewayState } from '@shared/gateway'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { useAttentionReads } from '@/lib/attention-reads'
import { NO_TICKETS, useWaitingTickets } from '@/lib/waiting-tickets'
import { useConnection } from '@/stores/connection'
import { ticket } from '@/test/github-work'
import { useAttentionPanel } from '~/stores/attention'
import { useDeviceAccess } from '~/stores/device-access'
import { useGateway } from '~/stores/gateway'
import { useSettings } from '~/stores/settings'
import { TruthBadge } from './TruthBadge'

const start = vi.fn(async () => {})
const rpc = { methods: ['work.status'] as string[] | null, on: () => () => {} }
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))

function gateway(state: GatewayState) {
  useGateway.setState({ status: { ...STOPPED_GATEWAY, state }, busy: false, start })
}

beforeEach(() => {
  start.mockClear()
  useRuntimeSignals.getState().reset()
  useAttentionPanel.setState({ open: false })
  useAttentionReads.setState({}, true)
  rpc.methods = null
  useSettings.setState((s) => ({
    settings: { ...s.settings, gateway: { ...s.settings.gateway, mode: 'managed' } },
  }))
})
afterEach(() => useRuntimeSignals.getState().reset())

describe('TruthBadge (desktop)', () => {
  it('says Offline and offers Start gateway when the managed gateway is stopped', () => {
    gateway('stopped')
    useConnection.getState().setState('disconnected')
    render(<TruthBadge />)
    const badge = screen.getByRole('button', { name: /Runtime status: Offline/ })
    expect(badge).toHaveAttribute('data-tone', 'danger')
    fireEvent.click(badge)
    const pop = screen.getByRole('dialog', { name: 'Runtime status' })
    expect(pop).toHaveTextContent('The gateway process is not running.')
    const actions = within(pop).getAllByRole('button')
    expect(actions).toHaveLength(1)
    fireEvent.click(actions[0]!)
    expect(start).toHaveBeenCalledTimes(1)
  })

  it('retries instead for an external gateway it cannot start', () => {
    useSettings.setState((s) => ({
      settings: { ...s.settings, gateway: { ...s.settings.gateway, mode: 'external' } },
    }))
    gateway('error')
    useConnection.getState().setState('disconnected')
    render(<TruthBadge />)
    fireEvent.click(screen.getByRole('button', { name: /Runtime status/ }))
    expect(screen.getByRole('button', { name: 'Retry connection' })).toBeInTheDocument()
  })

  it('is Ready and live over a running gateway with a clean report', () => {
    gateway('running')
    act(() => {
      useRuntimeSignals.setState({
        everConnected: true,
        lastFrameAt: Date.now(),
        doctor: { status: 'ready', ready: true, counts: { error: 0 }, findings: [], fetchedAt: 1 },
      })
      useConnection.getState().setState('connected')
    })
    render(<TruthBadge />)
    const badge = screen.getByRole('button', { name: /Runtime status: Ready, Live · \d+ s/ })
    expect(badge).toHaveAttribute('data-state', 'ready')
    fireEvent.click(badge)
    fireEvent.click(screen.getByRole('button', { name: 'Show what needs you' }))
    expect(useAttentionPanel.getState().open).toBe(true)
  })

  describe('says how many wait', () => {
    const facts = () => {
      gateway('running')
      act(() => {
        useRuntimeSignals.setState({ everConnected: true, connectedAt: 1_000 })
        useConnection.getState().setState('connected')
      })
      render(<TruthBadge />)
      fireEvent.click(screen.getByRole('button', { name: /Runtime status/ }))
      return screen.getByRole('dialog', { name: 'Runtime status' })
    }
    afterEach(() => useWaitingTickets.setState(NO_TICKETS))

    it('"at least" when the gateway has more tickets than it lists', () => {
      useWaitingTickets.setState({
        tickets: [ticket(1, { stage: 'needs_you' }), ticket(2, { stage: 'needs_you' })],
        more: true,
      })
      expect(facts()).toHaveTextContent('At least 2 waiting on you')
    })

    it('none only once the gateway has answered for the tickets, and for holds, on this connection', () => {
      rpc.methods = ['work.status']
      useAttentionReads.setState({ github: { at: 999, failed: false } })
      const pop = facts()
      expect(pop).toHaveTextContent('Can’t tell what needs you')
      act(() => useAttentionReads.setState({ github: { at: 1_001, failed: true } }))
      expect(pop).toHaveTextContent('Can’t tell what needs you')
      act(() => useAttentionReads.setState({ github: { at: 1_002, failed: false } }))
      // Others may wait for a hold of changes: that is read beside them.
      expect(pop).toHaveTextContent('Can’t tell what needs you')
      act(() => useAttentionReads.setState({ held: { at: 1_003, failed: false } }))
      expect(pop).toHaveTextContent('Nothing is waiting on you')
    })

    it('not while the gateway holds this Mac for pairing, nor before the first connection', () => {
      const pop = facts()
      act(() => useDeviceAccess.setState({ enroll: true }))
      expect(pop).toHaveTextContent('Can’t tell what needs you')
      act(() => useDeviceAccess.setState({ enroll: false }))
      expect(pop).toHaveTextContent('Nothing is waiting on you')
      act(() => {
        useRuntimeSignals.getState().reset()
        useConnection.getState().setState('connecting')
      })
      expect(pop).toHaveTextContent('Can’t tell what needs you')
    })

    it('none, on a gateway without GitHub work', () => {
      expect(facts()).toHaveTextContent('Nothing is waiting on you')
    })
  })
})
