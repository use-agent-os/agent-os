// The app's own router and shell, whole, with the GitHub page in it: that the page is
// where the row and the key lead, and that the shell keeps it in step with the gateway.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY } from '@shared/gateway'
import { FakeRpc } from '@/test/fake-rpc'
import { FakeWork, ticket } from '@/test/github-work'

// The first import brings in the whole app, which takes seconds on a slow machine.
vi.setConfig({ testTimeout: 60_000 })

const METHODS = ['work.status', 'work.tickets', 'work.events', 'work.stop']

let rpc: FakeRpc
let work: FakeWork
beforeEach(() => {
  // Node's own refuses the signal that jsdom makes for a navigation.
  vi.stubGlobal(
    'Request',
    class {
      method = 'GET'
      signal: unknown
      constructor(
        readonly url: string,
        init?: { signal?: unknown },
      ) {
        this.signal = init?.signal
      }
    },
  )
  rpc = new FakeRpc()
  rpc.methods = METHODS
  work = new FakeWork(rpc)
  work.tickets = [ticket(7)]
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

async function start(hash: string) {
  window.location.hash = hash
  // A router for each test, as it reads the address when it is made; and so new stores.
  vi.resetModules()
  const { router } = await import('./routes')
  const { RouterProvider } = await import('react-router')
  const { KeyboardShortcutProvider } = await import('@/components/KeyboardShortcuts')
  const { providersFor } = await import('@/test/providers')
  const { useGateway } = await import('~/stores/gateway')
  render(
    <KeyboardShortcutProvider>
      <RouterProvider router={router} />
    </KeyboardShortcutProvider>,
    { wrapper: providersFor(rpc).wrapper },
  )
  // The shell asks main for the state of the gateway once; what it says is replaced then.
  await act(async () => {})
  await act(async () =>
    useGateway.setState({
      status: { ...STOPPED_GATEWAY, state: 'running', url: 'http://127.0.0.1:18791' },
    }),
  )
}
const press = () =>
  act(async () => {
    fireEvent.keyDown(document, { key: 'G', code: 'KeyG', metaKey: true, shiftKey: true })
  })
const page = () => screen.findByRole('heading', { name: 'GitHub', level: 1 })

it('#/github is the page', async () => {
  await start('#/github?ticket=t7')
  await page()
  expect(await screen.findByRole('region', { name: 'Details of #7' })).toBeInTheDocument()
})

it('⇧⌘G leads there from a chat', async () => {
  await start('#/sessions')
  expect(screen.queryByRole('heading', { name: 'GitHub', level: 1 })).toBeNull()
  await press()
  await page()
  expect(window.location.hash).toBe('#/github')
})

it('⇧⌘G leads nowhere on an older gateway', async () => {
  rpc.methods = ['sessions.list']
  await start('#/sessions')
  await press()
  expect(window.location.hash).toBe('#/sessions')
})

it('the shell has the page read again after a new connection', async () => {
  await start('#/github')
  await page()
  await waitFor(() => expect(document.querySelector('[data-ticket="t7"]')).toBeTruthy())
  work.tickets.push(ticket(8))
  await act(async () => rpc.emit('_hello', {}))
  await waitFor(() => expect(document.querySelector('[data-ticket="t8"]')).toBeTruthy())
})
