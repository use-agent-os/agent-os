// The parts of the pages that open in place: they open and close by themselves only, and
// at once where the answers of a request stand.
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { Outlet } from 'react-router'
import { beforeEach, expect, it } from 'vitest'
import { useApprovals, type Approval } from '@/services/approval-monitor'
import type { FakeRpc } from '@/test/fake-rpc'
import { renderRoutes } from '@/test/render-web'
import { FakeWork, ticket } from '@/test/web-github'
import { finishAll, letThingsMove, moves, withMotion } from '@/test/web-motion'
import { NOW, resetShellState, shellRpc } from '@/test/web-shell'
import { mandate, tradingRpc } from '@/test/web-trading'
import type { Mandate } from '@/views/trading/types'
import { webRoutes } from '@/web/app/WebApp'
import { LONG_TABLE } from './presets'

beforeEach(() => {
  resetShellState()
  letThingsMove()
})

const job = { id: 'j', name: 'Nightly', enabled: true, expression: '0 2 * * *' }
const jobs = () =>
  shellRpc()
    .handle('cron.list', { jobs: [job] })
    .handle('cron.runs', {
      runs: [{ id: 'r', runId: 'r', status: 'ok', summary: 'All is well' }],
    })
    .handle('cron.runOutput', { output: 'All is well' })
const usage = (count: number) =>
  shellRpc()
    .handle('usage.daily', () => {
      throw Object.assign(new Error('unknown method'), { code: 'METHOD_NOT_FOUND' })
    })
    .handle('usage.status', {
      sessions: Array.from({ length: count }, (_, i) => ({
        ...{ session: `agent:main:webchat:${i}`, inputTokens: 2, outputTokens: 1, costUsd: 1 },
        ...{ updatedAt: NOW - i },
        modelBreakdown: ['openai/a', 'openai/b'].map((model) => ({ model, inputTokens: 1 })),
      })),
    })
const channel = (pending: unknown[]) =>
  shellRpc()
    .handle('channels.status', { channels: [{ name: 'team', type: 'telegram' }] })
    .handle('channels.pairing.list', { channels: [{ name: 'team', pending, paired: [] }] })
const github = () => {
  const work = new FakeWork()
  work.tickets = [ticket(7, { stage: 'running' })]
  return work.rpc
}
const plans = (...statuses: Mandate['status'][]) =>
  tradingRpc().handle('trading.dca.list', {
    mandates: statuses.map((status, i) => mandate({ id: `dca_${i}`, status })),
  })
const automations = {
  path: '/trading',
  first: () => screen.queryByRole('radio', { name: 'Automations' }),
  press: '.trd-auto__history > summary',
}

interface Case {
  path: string
  rpc: () => FakeRpc
  /** What is pressed, after what opens its place. */
  press: string
  first?: string | (() => HTMLElement | null)
  before?: () => void
}
const waiting = {
  ...{ id: 'a', namespace: 'exec', toolName: 'exec_command', command: 'ls' },
  args: { command: 'ls', workdir: '/work', note: 'x'.repeat(400) },
} as unknown as Approval
const MOVES: Record<string, Case> = {
  'the output of a run': {
    ...{ path: '/automations', rpc: jobs, first: '[aria-label="History: Nightly"]' },
    press: '[role="dialog"] button[aria-expanded]',
  },
  'the delivery of a job': {
    ...{ path: '/automations', rpc: jobs, first: '[aria-label="Edit: Nightly"]' },
    press: '.am-details > summary',
  },
  'the models in Usage': {
    ...{ path: '/usage', rpc: () => usage(2), press: '.us-table button[aria-expanded]' },
  },
  'the details of a channel': {
    ...{ path: '/settings/channels', rpc: () => channel([]), press: '.set-disclosure > summary' },
  },
  'the value of a variable': {
    path: '/settings/environment',
    rpc: () =>
      shellRpc().handle('env.list', {
        vars: [{ name: 'KEY', isSet: true, category: 'custom', writable: true }],
      }),
    press: '[data-env-row] button[aria-expanded]',
  },
  'the history of an automation': { ...automations, rpc: () => plans('active') },
  'a ticket': { path: '/github', rpc: github, press: '.gh-ticket button[aria-expanded]' },
}
const STILL: Record<string, Case> = {
  'a channel while someone waits to be let in': {
    path: '/settings/channels',
    rpc: () => channel([{ sender_id: 1, username: 'anna' }]),
    press: '.set-disclosure > summary',
  },
  'an approval in Settings': {
    path: '/settings/approvals',
    rpc: shellRpc,
    press: '.req-panel .set-disclosure > summary',
    before: () => useApprovals.setState({ pending: [waiting] }),
  },
  'an automation while another one waits for approval': {
    ...automations,
    rpc: () => plans('active', 'awaiting_approval'),
  },
  'a very long table': {
    path: '/usage',
    rpc: () => usage(LONG_TABLE + 1),
    press: '.us-table button[aria-expanded]',
  },
}

async function at({ path, rpc, press, first, before }: Case) {
  act(() => before?.())
  renderRoutes([{ element: withMotion(<Outlet />), children: webRoutes }], {
    initialEntries: [path],
    rpc: rpc(),
  })
  await screen.findByTestId('motion-ready')
  const find = (what: NonNullable<Case['first']>) =>
    waitFor(() => {
      const found = typeof what === 'string' ? document.querySelector<HTMLElement>(what) : what()
      expect(found, `${what}`).not.toBeNull()
      return found!
    })
  if (first) fireEvent.click(await find(first))
  await find(press)
  const button = () => document.querySelector<HTMLElement>(press)!
  const open = () =>
    button().tagName === 'SUMMARY'
      ? (button().parentElement as HTMLDetailsElement).open
      : button().getAttribute('aria-expanded') === 'true'
  return async () => {
    act(finishAll)
    await act(async () => void fireEvent.click(button()))
    return [open(), moves().filter((one) => one.startsWith('height')).length]
  }
}

it.each(Object.entries(MOVES))('%s opens and closes bit by bit', async (_, one) => {
  const press = await at(one)
  expect(await press()).toEqual([true, 1])
  expect(await press()).toEqual([false, 1])
})

it.each(Object.entries(STILL))('%s: at once', async (_, one) => {
  const press = await at(one)
  expect(await press()).toEqual([true, 0])
  expect(await press()).toEqual([false, 0])
})
