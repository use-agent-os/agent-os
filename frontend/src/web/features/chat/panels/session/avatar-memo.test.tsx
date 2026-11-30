import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { renderRoutes } from '@/test/render-web'
import { SessionTab } from './SessionTab'
import * as avatar from '@/lib/subagent-avatar'

// The generator, counted: every call below is one avatar being built.
vi.mock('@/lib/subagent-avatar', async (original) => {
  const actual = await original<typeof import('@/lib/subagent-avatar')>()
  return { ...actual, avatarFor: vi.fn(actual.avatarFor), avatarShapes: vi.fn(actual.avatarShapes) }
})

const PARENT = 'agent:main:webchat:demo'

afterEach(() => {
  vi.useRealTimers()
})

it('does not build a row’s avatar again while the clock of a running sibling ticks', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  const started = Date.now()
  const children = ['a', 'b', 'c'].map((id, i) => ({
    key: `agent:main:subagent:${id}`,
    label: `Child ${id}`,
    status: i === 0 ? 'running' : 'done',
    created_at: started,
    started_at: started,
    ended_at: i === 0 ? null : started + 1000,
  }))
  const rpc = new FakeRpc()
  rpc
    .handle('sessions.list', { sessions: [] })
    .handle('sessions.subscribe', null)
    .handle('sessions.unsubscribe', null)
    .handle('sessions.children', () => ({
      key: PARENT,
      children: structuredClone(children),
      total: 3,
      offset: 0,
      has_more: false,
    }))
    .handle('checkpoints.summary', { key: PARENT, available: false, reason: 'no_checkpoints' })
  renderRoutes([{ path: '/', element: <SessionTab sessionKey={PARENT} agentId="main" active /> }], {
    rpc,
  })
  const rows = () =>
    within(screen.getByRole('list', { name: 'Subagents of this session' })).getAllByRole('link')
  await waitFor(() => expect(rows()).toHaveLength(3))
  const svgs = rows().map((row) => row.querySelector('[data-slot="subagent-avatar"]'))
  expect(vi.mocked(avatar.avatarFor)).toHaveBeenCalledTimes(3)
  expect(vi.mocked(avatar.avatarShapes)).toHaveBeenCalledTimes(3)

  // Four ticks of the running row's clock, and a poll that swaps the page in.
  const shown = rows()[0]!.querySelector('.ws-subagent-time')!.textContent
  await act(() => vi.advanceTimersByTimeAsync(5200))
  expect(rows()[0]!.querySelector('.ws-subagent-time')!.textContent).not.toBe(shown)
  expect(rpc.callsTo('sessions.children').length).toBeGreaterThan(1)
  expect(vi.mocked(avatar.avatarFor)).toHaveBeenCalledTimes(3)
  expect(vi.mocked(avatar.avatarShapes)).toHaveBeenCalledTimes(3)
  expect(rows().map((row) => row.querySelector('[data-slot="subagent-avatar"]'))).toEqual(svgs)
})
