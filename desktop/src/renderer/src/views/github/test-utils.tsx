// The GitHub page in a shell of its own, over the fake gateway both apps share. The
// connection behaves as the real one: nothing is sent while it is down, and what
// waits for it goes out once it is back.
import { act, render, screen, waitFor } from '@testing-library/react'
import { useEffect } from 'react'
import { MemoryRouter, Outlet, Route, Routes, useLocation, useNavigate } from 'react-router'
import { toast, Toaster } from 'sonner'
import { expect } from 'vitest'
import { STOPPED_GATEWAY, type GatewayStatus } from '@shared/gateway'
import { DEFAULT_SETTINGS } from '@shared/settings'
import { noteOperatorHello, useOperatorStanding } from '@/lib/operator-standing'
import type { RpcState } from '@/lib/ws-rpc'
import { useConnection } from '@/stores/connection'
import { FakeRpc } from '@/test/fake-rpc'
import type { WorkChange } from '@/lib/protocol/work_change.generated'
import { FakeChanges } from '@/test/github-change'
import { FakeWork } from '@/test/github-work'
import { providersFor } from '@/test/providers'
import { useAttentionPanel } from '~/stores/attention'
import { NO_DEVICE_ACCESS, useDeviceAccess } from '~/stores/device-access'
import { useGateway } from '~/stores/gateway'
import { useSettings } from '~/stores/settings'
import { useUi } from '~/stores/ui'
import { GitHubView } from './GitHubView'
import { useGitHubGateway, useGitHubSync } from './use-github-sync'

export const METHODS = ['work.status', 'work.tickets', 'work.events', 'work.stop']
export const CHANGE_METHODS = [
  ...METHODS,
  ...['get', 'diff', 'approve', 'revise', 'discard'].map((name) => `work.change.${name}`),
]

export class GatewayRpc extends FakeRpc {
  override methods: string[] | null = METHODS
  reconnects: unknown[] = []

  override waitForConnection(): Promise<void> {
    if (this.state === 'connected') return Promise.resolve()
    return new Promise((resolve) => {
      const off = this.on('_state', (state) => {
        if (state !== 'connected') return
        off()
        resolve()
      })
    })
  }

  override async call<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T> {
    if (this.state !== 'connected') throw new Error('Not connected')
    return super.call<T>(method, params)
  }

  override reconnect(options?: unknown): void {
    this.reconnects.push(options)
  }

  /** Every `work.*` request sent so far. */
  get asked(): string[] {
    return this.calls.map((call) => call.method).filter((name) => name.startsWith('work.'))
  }
}

/** What the gateway's hello says about this app: the owner's, or refused for *via*. */
export function standing(via: string | null): void {
  noteOperatorHello({ auth: { operator: { proved: via === null, via, presented: false } } })
}

export function gatewayStatus(extra: Partial<GatewayStatus> = {}): void {
  useGateway.setState({
    status: { ...STOPPED_GATEWAY, state: 'running', url: 'http://127.0.0.1:18791', ...extra },
  })
}

/** Managed is the default: *pid* names the process when the app started it. */
export function gatewayMode(mode: 'managed' | 'external', host = '127.0.0.1'): void {
  const settings = structuredClone(DEFAULT_SETTINGS)
  Object.assign(settings.gateway, { mode, host })
  useSettings.setState({ settings })
}

export function connection(rpc: FakeRpc, state: RpcState): void {
  act(() => {
    useConnection.setState({ state })
    rpc.setState(state)
  })
}

/** Everything the page reads besides the gateway, as after a start of the app. */
export function resetStores(): void {
  gatewayStatus({ pid: 4242 })
  gatewayMode('managed')
  useConnection.setState({ state: 'connected' })
  useOperatorStanding.setState(useOperatorStanding.getInitialState(), true)
  useDeviceAccess.setState({ ...NO_DEVICE_ACCESS })
  useGitHubGateway.setState({ epoch: 0, awaited: false, checking: false, hellos: 0 })
  useAttentionPanel.setState({ open: false })
  useUi.setState({ settingsOpen: false, settingsSection: 'overview' })
  standing(null)
  toast.dismiss()
}

/** Where the app is, as `/path?search`, and a way to send it elsewhere. */
export const at: { path: string; go: (to: string) => void } = { path: '', go: () => {} }

function Shell() {
  useGitHubSync()
  const { pathname, search } = useLocation()
  const navigate = useNavigate()
  useEffect(() => {
    at.path = `${pathname}${search}`
    at.go = (to) => void navigate(to)
  }, [pathname, search, navigate])
  return (
    <>
      <main>
        <Outlet />
      </main>
      <Toaster />
    </>
  )
}

export function mount<W extends FakeWork = FakeWork>(
  path = '/github',
  rpc = new GatewayRpc(),
  gateway = (rpc: GatewayRpc) => new FakeWork(rpc) as W,
) {
  const work = gateway(rpc)
  const { wrapper, queryClient } = providersFor(rpc)
  const show = () =>
    render(
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route element={<Shell />}>
            <Route path="/github" element={<GitHubView />} />
            <Route path="*" element={<p>Another place</p>} />
          </Route>
        </Routes>
      </MemoryRouter>,
      { wrapper },
    )
  return { work, rpc, queryClient, show }
}

/** Mount the change of ticket 7, as *prepare* leaves it, and wait until it was read. */
export async function openChange(
  versions: WorkChange[],
  {
    path = '/github?review=t7',
    prepare,
  }: { path?: string; prepare?: (work: FakeChanges) => void } = {},
) {
  const rpc = new GatewayRpc()
  rpc.methods = CHANGE_METHODS
  const page = mount(path, rpc, (it) => new FakeChanges(it, ...versions))
  prepare?.(page.work)
  const view = page.show()
  await screen.findByRole('heading', { level: 1 })
  // What the change says can lead to one more read, such as whether its ticket waits.
  for (let round = 0; round < 2; round++) {
    await waitFor(() => expect(page.queryClient.isFetching()).toBe(0))
    await act(async () => {})
  }
  return { ...page, view }
}

/** Mount, let *prepare* fill the gateway, and wait until every list answered. */
export async function open(prepare?: (work: FakeWork) => void, path?: string) {
  const page = mount(path)
  prepare?.(page.work)
  const view = page.show()
  await screen.findByRole('heading', { name: 'GitHub', level: 1 })
  await waitFor(() => {
    expect(source()).toBeTruthy()
    if (source()?.dataset.source !== 'off')
      expect(area('decisions')?.querySelector('p + *')).toBeTruthy()
    expect(document.querySelector('[data-state="unknown"] .sr-only + .wsp-wait')).toBeNull()
  })
  // The answers of one round arrive together.
  await act(async () => {})
  return { ...page, view }
}

export const area = (name: 'needs' | 'tickets' | 'decisions') =>
  document.querySelector<HTMLElement>(`[data-area="${name}"]`)
export const source = () => document.querySelector<HTMLElement>('[data-source]')
export const row = (number: number) =>
  document.querySelector<HTMLElement>(`button[data-ticket="t${number}"]`)
export const listed = () =>
  [...document.querySelectorAll<HTMLElement>('button[data-ticket]')].map((b) => b.dataset.ticket)
