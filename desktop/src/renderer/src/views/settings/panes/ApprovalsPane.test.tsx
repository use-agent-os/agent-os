import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { toast } from 'sonner'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY } from '@shared/gateway'
import { useApprovals } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { useGateway } from '~/stores/gateway'
import { useSettings } from '~/stores/settings'
import { useUi } from '~/stores/ui'
import { useDraftStore } from '../memory/drafts'
import { SettingsPanel } from '../SettingsPanel'
import { ApprovalsPane } from './ApprovalsPane'

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn(), info: vi.fn() },
}))
const rpcCall = vi.fn()
vi.mock('@/app/providers', () => ({
  useRpc: () => ({ call: rpcCall, waitForConnection: async () => {}, on: () => () => {} }),
}))
const fetchMock = vi.fn()

let gateway: {
  revision: string | null
  permissions: unknown
  flags: Record<string, unknown>
}
let failing: Record<string, unknown>

async function fake(method: string, params?: Record<string, unknown>): Promise<unknown> {
  if (failing[method]) throw failing[method]
  const config = { permissions: gateway.permissions }
  if (method === 'config.snapshot') return { revision: gateway.revision, config, ...gateway.flags }
  if (method === 'config.get') return config
  if (method === 'config.patch') {
    if (params?.expectedRevision !== gateway.revision) {
      throw new Error('config revision mismatch: expected a, current b; refresh and retry')
    }
    const patches = params?.patches as Record<string, unknown>
    gateway.permissions = {
      ...(gateway.permissions as object),
      mode: patches['permissions.mode'],
    }
    gateway.revision += '+'
    gateway.flags = { pendingRestart: true }
    return { restartRequired: true }
  }
  return {}
}

/** The chat toolbar's read, which names what Default stands for. */
function ChatConfig() {
  const query = useQuery({
    queryKey: ['config.get', 'chat-toolbar'],
    queryFn: () => rpcCall('config.get') as Promise<{ permissions: { mode: string } }>,
  })
  return <output>{query.data?.permissions.mode ?? 'none'}</output>
}

function renderPane(children: React.ReactNode = <ApprovalsPane />) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <div role="dialog" tabIndex={-1}>
        {children}
      </div>
    </QueryClientProvider>,
  )
}
const patches = () =>
  rpcCall.mock.calls.filter(([m]) => m === 'config.patch').map(([, params]) => params)
const radio = (name: string) => screen.getByRole('radio', { name: new RegExp(`^${name}`) })
const ready = () => screen.findByRole('radiogroup', { name: 'Permission mode' })
const click = (el: HTMLElement) => fireEvent.click(el)
const save = () => click(screen.getByRole('button', { name: 'Save' }))
const question = () => within(screen.getByRole('alertdialog'))
function connectTo(url: string) {
  useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'running', url } })
}

beforeEach(() => {
  gateway = { revision: 'r1', permissions: { mode: 'auto', default_mode: 'bypass' }, flags: {} }
  failing = {}
  rpcCall.mockReset()
  rpcCall.mockImplementation(fake)
  fetchMock.mockReset()
  vi.mocked(toast.success).mockReset()
  vi.stubGlobal('fetch', fetchMock)
  // jsdom has no scrolling, which the Settings sheet does on a new section.
  Element.prototype.scrollTo = vi.fn() as never
  useDraftStore.setState({ drafts: {} })
  useApprovals.setState({ elevatedMode: '', pending: [] })
  useConnection.setState({ state: 'connected' })
  connectTo('http://127.0.0.1:18791')
})

describe('ApprovalsPane', () => {
  it('is found by searching Settings, with nothing pending, and picked with the keyboard', async () => {
    const user = userEvent.setup()
    useUi.setState({ settingsOpen: true, settingsSection: 'about' })
    renderPane(<SettingsPanel />)
    await user.type(screen.getByRole('searchbox', { name: 'Search settings' }), 'permission mode')
    await user.keyboard('{Enter}')
    const group = within(await ready())
    expect(group.getAllByRole('radio')).toHaveLength(3)
    act(() => radio('Auto').focus())
    await user.keyboard('{ArrowUp}')
    expect(radio('Ask')).toBeChecked()
    expect(radio('Ask')).toHaveFocus()
    // One Tab stop: the next one is past the group.
    await user.tab()
    expect(group.queryAllByRole('radio').some((r) => r === document.activeElement)).toBe(false)
    expect(patches()).toEqual([])
    act(() => useUi.setState({ settingsOpen: false }))
  })

  it.each([
    ['ask', 'Ask'],
    ['auto', 'Auto'],
    ['bypass', 'Bypass permissions'],
  ])('shows the saved mode %s', async (mode, label) => {
    gateway.permissions = { mode, default_mode: 'bypass' }
    renderPane()
    await ready()
    expect(radio(label)).toBeChecked()
    expect(screen.getAllByRole('radio', { checked: true })).toHaveLength(1)
    expect(Boolean(screen.queryByText(/the agent can delete files/))).toBe(mode === 'bypass')
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
  })

  it('shows what an unset or an older setting stands for, and writes nothing', async () => {
    gateway.permissions = { mode: null, default_mode: 'bypass' }
    const first = renderPane()
    await ready()
    expect(radio('Auto')).toBeChecked()
    expect(screen.getByText(/Not set on this gateway/)).toBeInTheDocument()
    first.unmount()
    gateway.permissions = { mode: null, default_mode: 'full' }
    renderPane()
    expect(await screen.findByText(/stands for Bypass permissions/)).toBeInTheDocument()
    expect(radio('Bypass permissions')).toBeChecked()
    expect(patches()).toEqual([])
  })

  it('writes the one field on the revision that was read, once', async () => {
    renderPane(
      <>
        <ApprovalsPane />
        <ChatConfig />
      </>,
    )
    await ready()
    click(radio('Ask'))
    expect(patches()).toEqual([])
    const button = screen.getByRole('button', { name: 'Save' })
    act(() => {
      button.click()
      button.click()
    })
    await waitFor(() => expect(screen.queryByRole('button', { name: /Sav/ })).toBeNull())
    expect(patches()).toEqual([{ patches: { 'permissions.mode': 'ask' }, expectedRevision: 'r1' }])
    expect(radio('Ask')).toBeChecked()
    // The gateway still runs the old one until it restarts, and the page says so.
    expect(screen.getByText(/running an older configuration/)).toBeInTheDocument()
    await waitFor(() => expect(document.querySelector('output')).toHaveTextContent('ask'))
    // Nothing but the setting: no session's mode, no queue, no approval.
    const methods = new Set(rpcCall.mock.calls.map(([m]) => m))
    expect(methods).toEqual(new Set(['config.snapshot', 'config.get', 'config.patch']))
    expect(fetchMock).not.toHaveBeenCalled()
    expect(useApprovals.getState().elevatedMode).toBe('')
  })

  it('asks before Bypass permissions becomes the default, and a no writes nothing', async () => {
    renderPane()
    await ready()
    click(radio('Bypass permissions'))
    expect(screen.getByText(/the agent can delete files/)).toBeInTheDocument()
    save()
    expect(question().getByText(/the agent can delete files/)).toBeInTheDocument()
    click(question().getByRole('button', { name: 'Cancel' }))
    save()
    fireEvent.keyDown(screen.getByRole('alertdialog'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(patches()).toEqual([])
    click(screen.getByRole('button', { name: 'Revert' }))
    expect(radio('Auto')).toBeChecked()
    expect(patches()).toEqual([])

    click(radio('Bypass permissions'))
    save()
    const yes = question().getByRole('button', { name: 'Save as default' })
    act(() => {
      yes.click()
      yes.click()
    })
    await waitFor(() => expect(screen.queryByRole('button', { name: /Sav/ })).toBeNull())
    expect(patches()).toEqual([
      { patches: { 'permissions.mode': 'bypass' }, expectedRevision: 'r1' },
    ])
  })

  it('leaves Bypass permissions without a question', async () => {
    gateway.permissions = { mode: 'bypass' }
    renderPane()
    await ready()
    click(radio('Auto'))
    save()
    expect(screen.queryByRole('alertdialog')).toBeNull()
    await waitFor(() => expect(patches()).toHaveLength(1))
  })

  it('does not write over a newer configuration', async () => {
    renderPane()
    await ready()
    click(radio('Bypass permissions'))
    save()
    // Another client saves while the question is open.
    gateway.revision = 'r2'
    gateway.permissions = { mode: 'ask' }
    click(question().getByRole('button', { name: 'Save as default' }))
    expect(await screen.findByText(/The gateway now has Ask/)).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('Not saved: the configuration changed')
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
    expect(gateway.permissions).toEqual({ mode: 'ask' })

    click(screen.getByRole('button', { name: 'Keep my change' }))
    // Kept is not saved: the question comes again.
    expect(screen.queryByRole('alertdialog')).toBeNull()
    save()
    click(question().getByRole('button', { name: 'Save as default' }))
    await waitFor(() => expect(patches()).toHaveLength(2))
    expect(patches()[1]).toEqual({
      patches: { 'permissions.mode': 'bypass' },
      expectedRevision: 'r2',
    })
  })

  it.each([
    [
      new Error("these settings are the user's to change; an agent cannot set permissions.mode"),
      /takes this only from its owner/,
    ],
    [
      new Error(
        "1 validation error for GatewayConfig\npermissions.mode\n  Input should be 'ask' [type=literal_error]",
      ),
      /did not accept the mode. Input should be 'ask'/,
    ],
    [new Error('connection lost'), /Could not confirm the save: connection lost/],
  ])('keeps the pick and says why a save failed (%#)', async (error, text) => {
    renderPane()
    await ready()
    failing['config.patch'] = error
    click(radio('Ask'))
    save()
    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    expect(radio('Ask')).toBeChecked()
    expect(gateway.permissions).toMatchObject({ mode: 'auto' })
    failing = {}
    save()
    await waitFor(() => expect(gateway.permissions).toMatchObject({ mode: 'ask' }))
  })

  it('is read-only while the gateway takes no safe write', async () => {
    gateway.flags = { writeBlocked: true }
    gateway.revision = null
    const first = renderPane()
    await ready()
    expect(screen.getByText(/config.toml changed outside AgentOS/)).toBeInTheDocument()
    expect(radio('Ask')).toBeDisabled()
    first.unmount()
    gateway.flags = {}
    renderPane()
    expect(await screen.findByText(/too old to protect/)).toBeInTheDocument()
    expect(radio('Ask')).toBeDisabled()
  })

  it('reads nothing while there is no gateway', () => {
    useConnection.setState({ state: 'disconnected' })
    renderPane()
    expect(screen.getByText('Start the gateway to configure this.')).toBeInTheDocument()
    expect(rpcCall).not.toHaveBeenCalled()
  })

  it('says it cannot read the settings, and reads them again on request', async () => {
    failing['config.snapshot'] = Object.assign(new Error('no'), { code: 'UNAUTHORIZED' })
    renderPane()
    expect(await screen.findByText(/does not let this app read/)).toBeInTheDocument()
    failing = {}
    gateway.permissions = { mode: 'everything' }
    click(screen.getByRole('button', { name: 'Try again' }))
    // Not a mode, and not shown as an unset one either.
    expect(await screen.findByText(/did not report a permission mode/)).toBeInTheDocument()
    expect(screen.queryByRole('radio')).toBeNull()
    gateway.permissions = { mode: 'ask' }
    click(screen.getByRole('button', { name: 'Try again' }))
    await ready()
    expect(radio('Ask')).toBeChecked()
  })

  it('takes neither a pick nor a question to another gateway', async () => {
    renderPane()
    await ready()
    click(radio('Bypass permissions'))
    save()
    gateway = { revision: 'other', permissions: { mode: 'ask' }, flags: {} }
    act(() => connectTo('http://127.0.0.1:18999'))
    await waitFor(() => expect(radio('Ask')).toBeChecked())
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(patches()).toEqual([])
  })

  it('says nothing on a gateway that was switched to while saving', async () => {
    let finish = () => {}
    rpcCall.mockImplementation(async (method: string, params?: Record<string, unknown>) => {
      if (method === 'config.patch') await new Promise<void>((done) => (finish = done))
      return fake(method, params)
    })
    renderPane()
    await ready()
    click(radio('Ask'))
    save()
    await waitFor(() => expect(patches()).toHaveLength(1))
    act(() => connectTo('http://127.0.0.1:18999'))
    await act(async () => finish())
    await ready()
    expect(toast.success).not.toHaveBeenCalled()
    expect(useDraftStore.getState().drafts).toEqual({})
  })

  it('names the restart of a gateway on another host', async () => {
    gateway.flags = { pendingRestart: true }
    const settings = useSettings.getState().settings
    useSettings.setState({
      settings: { ...settings, gateway: { ...settings.gateway, mode: 'external' } },
    })
    renderPane()
    expect(await screen.findByText(/Restart it on its host/)).toBeInTheDocument()
    useSettings.setState({ settings })
  })
})
