// The lists of the pages: a row that goes closes its gap, a new one makes its room, and
// what is there when a page opens comes in with the page. What holds the answers of a
// request only fades.
import '@/test/web'
import { act, configure, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { use } from 'react'
import { Outlet, type RouteObject } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useDeviceGate } from '@/lib/device-gate'
import { useApprovals, type Approval } from '@/services/approval-monitor'
import type { FakeRpc } from '@/test/fake-rpc'
import { renderRoutes } from '@/test/render-web'
import { stubMatchMedia } from '@/test/web'
import { NOW, resetShellState, sessionRow, shellRpc } from '@/test/web-shell'
import { webRoutes } from '@/web/app/WebApp'
import { MotionContext } from './motion-state'
import { MotionProvider } from './MotionProvider'

Object.defineProperty(HTMLElement.prototype, 'animate', {
  configurable: true,
  value: () => ({ cancel() {} }),
})

// Each page loads its own chunk, and a movement takes its time.
vi.setConfig({ testTimeout: 20_000 })
configure({ asyncUtilTimeout: 5_000 })

/** In the page once the library that moves things has loaded. */
const Ready = () => (use(MotionContext).loaded ? <i data-testid="ready" /> : null)

beforeEach(() => {
  resetShellState()
  useDeviceGate.setState(useDeviceGate.getInitialState(), true)
  // The setup of the tests asks for reduced motion.
  stubMatchMedia(() => false)
})

async function openPage(path: string, rpc: FakeRpc = shellRpc()) {
  const routes: RouteObject[] = [
    {
      element: (
        <MotionProvider>
          <Ready />
          <Outlet />
        </MotionProvider>
      ),
      children: webRoutes,
    },
  ]
  const view = renderRoutes(routes, { initialEntries: [path], rpc })
  await screen.findByTestId('ready')
  return view
}

interface Case {
  path: string
  /** What the gateway answers for these things. */
  rpc(names: readonly string[]): FakeRpc
  /** Around the rows. */
  rows: string
}
const tool = { transport: 'streamable_http', url: 'https://example.com/mcp', args: [], env: {} }
const LISTS: Record<string, Case> = {
  'Scheduled jobs': {
    path: '/automations',
    rpc: (names) =>
      shellRpc().handle('cron.list', () => ({
        jobs: names.map((name) => ({ id: name, name, enabled: true, expression: '0 8 * * *' })),
      })),
    rows: '.am-list > li',
  },
  'Task Manager': {
    path: '/tasks',
    rpc: (names) =>
      shellRpc().handle('tasks.active', (params: { includeLive?: boolean }) => ({
        now: NOW,
        tasks: (params.includeLive === false ? [] : names).map((title) => ({
          ...{ taskId: title, sessionKey: `agent:main:webchat:${title}`, agentId: 'main' },
          ...{ kind: 'chat', title, status: 'running', startedAt: NOW - 1000, cancel: 'session' },
          usage: { totalTokens: 0, costUsd: 0 },
        })),
      })),
    rows: '[data-task-id]',
  },
  Sessions: {
    path: '/sessions',
    rpc: (names) =>
      shellRpc().handle('sessions.list', () => ({
        sessions: names.map((name, i) =>
          sessionRow(`agent:main:webchat:${name}`, { display_name: name, updated_at: NOW - i }),
        ),
      })),
    rows: '.sx-table tbody > tr',
  },
  'MCP servers': {
    path: '/settings/mcp',
    rpc: (names) =>
      shellRpc().handle('config.snapshot', () => ({
        config: { mcp: { enabled: true, servers: names.map((name) => ({ name, ...tool })) } },
        revision: names.join(),
      })),
    rows: 'section[aria-labelledby="mcp-servers-title"] .set-list > li',
  },
  Agents: {
    path: '/settings/agents',
    rpc: (names) =>
      shellRpc().handle('agents.list', () => ({
        agents: names.map((name) => ({ id: name, name, type: 'custom' })),
      })),
    rows: 'li:has(> div > article)',
  },
  Channels: {
    path: '/settings/channels',
    rpc: (names) =>
      shellRpc().handle('channels.status', () => ({
        channels: names.map((name) => ({ name, type: 'telegram', status: 'running' })),
      })),
    rows: '[data-field-id="channels.pairing"] > li',
  },
  'People of a channel': {
    path: '/settings/channels',
    rpc: (names) =>
      shellRpc()
        .handle('channels.status', { channels: [{ name: 'team', type: 'telegram' }] })
        .handle('channels.pairing.list', () => ({
          channels: [
            {
              name: 'team',
              pending: [],
              paired: names.map((name) => ({ sender_id: name, username: name })),
            },
          ],
        })),
    rows: '.set-list > li',
  },
  'Curated memory': {
    path: '/settings/memory',
    rpc: (names) =>
      shellRpc().handle('memory.curated.get', (params: { target: string }) => ({
        ...{ agentId: 'main', usage: '', charCount: 1, charLimit: 9, loadFailed: false },
        target: params.target,
        entries: params.target === 'memory' ? [...names] : [],
      })),
    rows: '.set-list > li',
  },
  Environment: {
    path: '/settings/environment',
    rpc: (names) =>
      shellRpc().handle('env.list', () => ({
        vars: names.map((name) => ({ name, isSet: true, category: 'custom', writable: true })),
      })),
    rows: '[data-env-row]',
  },
  Skills: {
    path: '/settings/skills',
    rpc: (names) =>
      shellRpc().handle('skills.list', () => ({
        skills: names.map((name) => ({ name, status: 'ready', eligible: true })),
      })),
    rows: '.set-list > li',
  },
  Learning: {
    path: '/settings/learning',
    rpc: (names) =>
      shellRpc().handle('learning.preferences.list', () => ({
        ...{ enabled: true, activatedAt: '', revision: 'r', suppressed: {} },
        items: names.map((id) => ({
          ...{ id, agentId: 'main', preference: id, variant: 'v', variants: ['v'], count: 3 },
          ...{ status: 'pending', kind: 'preference', reason: '', instruction: id },
          ...{ createdAt: '2026-12-01T10:00:00Z', decidedAt: '' },
        })),
      })),
    rows: 'div:has(> div > article)',
  },
  'Paired devices': {
    path: '/settings/gateway',
    rpc: (names) =>
      shellRpc().handle('devices.list', () => ({
        state: 'ok',
        devices: names.map((name) => ({ deviceId: name, label: name, keyFormat: 'raw' })),
      })),
    rows: '[data-device-id]',
  },
}

describe('a list', () => {
  const rows = (selector: string) =>
    [...document.querySelectorAll<HTMLElement>(selector)].map((row) => {
      const name = /alpha|beta|gamma|new/.exec(row.textContent ?? '')?.[0]
      return row.hasAttribute('inert') ? `(${name})` : row.style.opacity === '0' ? `+${name}` : name
    })

  it.each(Object.entries(LISTS))('%s: closes a gap and makes room', async (_, one) => {
    const names = ['alpha', 'beta', 'gamma']
    const { queryClient } = await openPage(one.path, one.rpc(names))
    act(() => useDeviceGate.setState({ required: true }))
    // The first ones are simply there.
    await waitFor(() => expect(rows(one.rows)).toEqual(['alpha', 'beta', 'gamma']))
    const readAgain = () => act(() => void queryClient.invalidateQueries())
    names.splice(1, 1)
    readAgain()
    await waitFor(() => expect(rows(one.rows)).toEqual(['alpha', '(beta)', 'gamma']))
    await waitFor(() => expect(rows(one.rows)).toEqual(['alpha', 'gamma']))
    names.push('new')
    readAgain()
    await waitFor(() => expect(rows(one.rows)).toEqual(['alpha', 'gamma', '+new']))
    await waitFor(() => expect(rows(one.rows)).toEqual(['alpha', 'gamma', 'new']))
  })

  it('shows a filter and a sort at once', async () => {
    const user = userEvent.setup()
    await openPage('/automations', LISTS['Scheduled jobs']!.rpc(['alpha', 'beta', 'gamma']))
    await waitFor(() => expect(rows('.am-list > li')).toHaveLength(3))
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search jobs' }), {
      target: { value: 'beta' },
    })
    expect(rows('.am-list > li')).toEqual(['beta'])
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search jobs' }), {
      target: { value: '' },
    })
    expect(rows('.am-list > li')).toEqual(['alpha', 'beta', 'gamma'])
    await user.selectOptions(screen.getByRole('combobox'), 'name')
    await user.click(screen.getByRole('button', { name: /^Sort/ }))
    expect(rows('.am-list > li')).toEqual(['gamma', 'beta', 'alpha'])
  })

  it('does not push the answers to someone who waits to be let in', async () => {
    const names = ['alpha', 'beta', 'gamma']
    const rpc = LISTS.Channels!.rpc(names).handle('channels.pairing.list', {
      channels: [{ name: 'gamma', pending: [{ sender_id: 1, username: 'anna' }], paired: [] }],
    })
    const { queryClient } = await openPage('/settings/channels', rpc)
    await screen.findByText('@anna')
    // The list right after it was read again, before anything had the time to move.
    const seen: unknown[] = []
    const watch = new MutationObserver(() => seen.push(rows(LISTS.Channels!.rows)))
    watch.observe(document.querySelector('[data-field-id="channels.pairing"]')!, {
      ...{ childList: true, subtree: true, attributes: true },
    })
    names.splice(0, 1)
    act(() => void queryClient.invalidateQueries())
    await waitFor(() => expect(seen).not.toEqual([]))
    expect(seen[0]).toEqual(['gamma', 'beta'])
    watch.disconnect()
  })
})

describe('what holds the answers of a request', () => {
  const ask = (id: string): Approval =>
    ({ id, namespace: 'exec', toolName: 'exec_command', command: id }) as Approval
  const show = (...ids: string[]) => act(() => useApprovals.setState({ pending: ids.map(ask) }))

  it.each([
    ['the Inbox', '/inbox', '.ib-presence .ib-presence'],
    ['Settings › Approvals', '/settings/approvals', '.req-panel > div'],
  ])('%s: fades where it stands, then is gone', async (_, path, selector) => {
    show('alpha', 'beta')
    await openPage(path)
    const shown = () =>
      [...document.querySelectorAll<HTMLElement>(selector)].map((el) => {
        const name = /alpha|beta|gamma/.exec(el.textContent ?? '')?.[0]
        return `${name} ${[...el.classList].filter((one) => one.startsWith('anim-')).join()}`
      })
    // What is there when the page opens comes in with the page.
    await waitFor(() => expect(shown()).toEqual(['alpha ', 'beta ']))
    show('alpha', 'beta', 'gamma')
    expect(shown()).toEqual(['alpha ', 'beta ', 'gamma anim-fade-in'])
    show('beta', 'gamma')
    expect(shown()).toEqual(['alpha anim-leave', 'beta ', 'gamma anim-fade-in'])
    const leaving = document.querySelector<HTMLElement>(`${selector}.anim-leave`)!
    expect(leaving).toHaveAttribute('inert')
    // As it was, with its answers: what is below goes up once, when it is gone.
    expect(leaving.querySelector('.req-acts')).not.toBeNull()
    expect(leaving.querySelector('[data-open="false"]')).toBeNull()
    fireEvent.animationEnd(leaving)
    expect(shown()).toEqual(['beta ', 'gamma anim-fade-in'])
  })
})

describe('a page that opens', () => {
  const PAGES = ['/home', '/inbox', '/tasks', '/github', '/usage', '/trading', '/timeline']
  it.each([...new Set([...PAGES, ...Object.values(LISTS).map((one) => one.path)])])(
    '%s has no entrance beside its own',
    async (path) => {
      const one = Object.values(LISTS).find((list) => list.path === path)
      await openPage(path, one?.rpc(['alpha', 'beta']))
      act(() => useDeviceGate.setState({ required: true }))
      if (one) await waitFor(() => expect(document.querySelector(one.rows)).not.toBeNull())
      else await screen.findAllByRole('heading')
      const main = document.getElementById('main-content')!
      expect(main.querySelectorAll('.anim-enter, .anim-stagger')).toHaveLength(0)
    },
  )

  it('nor one in its stylesheet', () => {
    const styles = join('src/web', 'styles')
    for (const file of readdirSync(styles).filter((name) => /^(page-|overview)/.test(name)))
      expect(readFileSync(join(styles, file), 'utf8'), file).not.toMatch(/agentos-rise|stagger-i/)
  })

  it('Settings: the first section comes in with the page, the next one on its own', async () => {
    const { router } = await openPage('/settings/agents')
    const pane = () => screen.getByRole('region', { name: /settings$/i }).firstElementChild
    await waitFor(() => expect(pane()).not.toBeNull())
    expect(pane()).not.toHaveClass('anim-fade-in')
    await act(() => router.navigate('/settings/skills'))
    expect(pane()).toHaveClass('anim-fade-in')
  })
})
