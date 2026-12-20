import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it } from 'vitest'
import type { FakeRpc } from '@/test/fake-rpc'
import { NOW, renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { RpcError } from '@/lib/ws-rpc'
import type { TimelineEvent } from './logic'

const SESSION = 'agent:main:webchat:owner'
const OTHER = 'agent:main:webchat:other'
const CHILD = 'agent:coder:subagent:c1'

function ev(extra: Partial<TimelineEvent> & Pick<TimelineEvent, 'id' | 'kind'>): TimelineEvent {
  return {
    ts: NOW - 60_000,
    sessionKey: SESSION,
    title: null,
    state: 'done',
    ref: {},
    ...extra,
  }
}

const TURN_END = ev({
  id: 'turn:t1:end',
  kind: 'turn',
  ts: NOW - 30_000,
  ref: { taskId: 't1', phase: 'end', durationMs: 75_000 },
})
const TOOL = ev({ id: 'tool:9:0', kind: 'tool', ts: NOW - 40_000, title: 'exec_command' })
const TOOL_FAILED = ev({
  id: 'tool:9:1',
  kind: 'tool',
  ts: NOW - 40_000,
  title: 'read_file',
  state: 'failed',
})
const TOOL_UNNAMED = ev({ id: 'tool:8:0', kind: 'tool', ts: NOW - 45_000 })
const CHILD_STARTED = ev({
  id: `subagent:${CHILD}`,
  kind: 'subagent',
  ts: NOW - 50_000,
  state: 'running',
  ref: { childSessionKey: CHILD, childKind: 'subagent', agentId: 'coder' },
})
const ERROR = ev({
  id: 'error:t2',
  kind: 'error',
  ts: NOW - 20_000,
  state: 'failed',
  title: 'ProviderError',
  sessionKey: OTHER,
})
const APPROVAL = ev({
  id: 'approval:exec:a1',
  kind: 'approval',
  ts: NOW - 10_000,
  state: 'needs_you',
  title: 'exec_command',
  ref: { approvalId: 'a1', namespace: 'exec' },
})
const COMPACTION = ev({
  id: 'compaction:3',
  kind: 'compaction',
  ts: NOW - 55_000,
  title: 'auto',
  ref: { removed: 12, kept: 4, tokensBefore: 90_000, tokensAfter: 20_000 },
})

type Page = { events: TimelineEvent[]; nextCursor?: string | null; truncated?: boolean }

function timelineRpc(answer: (params: Record<string, unknown>) => Page): FakeRpc {
  return shellRpc()
    .handle('activity.timeline', (params: Record<string, unknown>) => ({
      nextCursor: null,
      truncated: false,
      ...answer(params),
      now: NOW,
    }))
    .handle('sessions.subscribe', { subscribed: true })
    .handle('sessions.unsubscribe', { subscribed: false })
    .handle('sessions.messages.subscribe', { subscribed: true })
    .handle('sessions.messages.unsubscribe', { subscribed: false })
}

const timelineCalls = (rpc: FakeRpc) => rpc.callsTo('activity.timeline')

function feed() {
  return screen.getByRole('feed', { name: /Events, the latest first/ })
}

beforeEach(() => {
  resetShellState()
})

describe('Activity timeline', () => {
  it('lists every session’s events by day with links to each session and the inbox', async () => {
    const rpc = timelineRpc(() => ({ events: [APPROVAL, ERROR, TURN_END, CHILD_STARTED] }))
    renderShell('/timeline', rpc)

    expect(
      await screen.findByRole('heading', { name: 'Activity timeline', level: 1 }),
    ).toBeVisible()
    await waitFor(() => feed())
    expect(screen.getByRole('heading', { name: 'Today', level: 2 })).toBeVisible()
    const items = within(feed()).getAllByRole('listitem')
    expect(items).toHaveLength(4)
    expect(within(items[0]!).getByText('Waiting for your approval: exec_command')).toBeVisible()
    expect(within(items[0]!).getByRole('link', { name: /Answer in the inbox/ })).toHaveAttribute(
      'href',
      '/inbox',
    )
    expect(within(items[1]!).getByText('Error: ProviderError')).toBeVisible()
    expect(within(items[1]!).getByRole('link', { name: /in webchat:other/ })).toHaveAttribute(
      'href',
      `/timeline?session=${encodeURIComponent(OTHER)}`,
    )
    expect(within(items[2]!).getByText('Turn finished')).toBeVisible()
    expect(within(items[2]!).getByText('ran 1m 15s')).toBeVisible()
    expect(within(items[3]!).getByText('Started a subagent')).toBeVisible()
    expect(within(items[3]!).getByRole('link', { name: /subagent:c1/ })).toHaveAttribute(
      'href',
      `/timeline?session=${encodeURIComponent(CHILD)}`,
    )
    expect(timelineCalls(rpc)[0]).toEqual({ limit: 100 })
    // The runtime-wide view offers only the kinds it can list.
    const kinds = screen.getByRole('group', { name: /Show these kinds of events/ })
    expect(
      within(kinds)
        .getAllByRole('button')
        .map((b) => b.textContent),
    ).toEqual(['Turns', 'Subagents', 'Scheduled', 'Errors', 'Approvals'])
    expect(screen.getByText(/Open a session to see its tool calls/)).toBeVisible()
  })

  it('shows one session’s tool calls by name, never naming an unnamed one', async () => {
    const rpc = timelineRpc(() => ({
      events: [TURN_END, TOOL_FAILED, TOOL, TOOL_UNNAMED, COMPACTION],
    }))
    renderShell(`/timeline?session=${encodeURIComponent(SESSION)}`, rpc)

    await waitFor(() => feed())
    expect(screen.getByRole('region', { name: `Showing one session: ${SESSION}` })).toBeVisible()
    expect(screen.getByRole('link', { name: /Open chat/ })).toHaveAttribute(
      'href',
      '/chat/main/webchat/owner',
    )
    const items = within(feed()).getAllByRole('listitem')
    expect(within(items[1]!).getByText('read_file').tagName).toBe('CODE')
    expect(within(items[1]!).getByText('failed')).toBeVisible()
    expect(within(items[2]!).getByText('exec_command').tagName).toBe('CODE')
    expect(within(items[2]!).getByText('worked')).toBeVisible()
    expect(within(items[3]!).getByText('Tool call')).toBeVisible()
    expect(within(items[4]!).getByText('Compacted the transcript')).toBeVisible()
    expect(
      within(items[4]!).getByText('12 messages summarized, 90.0K → 20.0K tokens'),
    ).toBeVisible()
    expect(timelineCalls(rpc)[0]).toEqual({ limit: 100, sessionKey: SESSION })
    await waitFor(() =>
      expect(rpc.callsTo('sessions.messages.subscribe')).toEqual([{ key: SESSION }]),
    )
  })

  it('loads older pages with the cursor and says where the record starts', async () => {
    const rpc = timelineRpc((params) =>
      params.before === 'c1'
        ? { events: [CHILD_STARTED], nextCursor: null }
        : { events: [TURN_END], nextCursor: 'c1' },
    )
    renderShell('/timeline', rpc)
    const older = await screen.findByRole('button', { name: 'Load older' })
    await userEvent.click(older)
    await waitFor(() => expect(within(feed()).getAllByRole('listitem')).toHaveLength(2))
    expect(timelineCalls(rpc).at(-1)).toEqual({ limit: 100, before: 'c1' })
    expect(screen.queryByRole('button', { name: 'Load older' })).toBeNull()
    expect(screen.getByText('The start of the record.')).toBeVisible()
  })

  it('says when a page stopped at its read budget and keeps the cursor', async () => {
    const rpc = timelineRpc((params) =>
      params.before === 'c1'
        ? { events: [TOOL] }
        : { events: [], nextCursor: 'c1', truncated: true },
    )
    renderShell(`/timeline?session=${encodeURIComponent(SESSION)}&kinds=tool`, rpc)
    expect(await screen.findByText(/Some older rows had nothing to show/)).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: 'Load older' }))
    await waitFor(() => expect(within(feed()).getAllByRole('listitem')).toHaveLength(1))
    expect(timelineCalls(rpc)[0]).toEqual({ limit: 100, sessionKey: SESSION, kinds: ['tool'] })
  })

  it('narrows the kinds with pressed toggles kept in the URL', async () => {
    const rpc = timelineRpc((params) => ({
      events: Array.isArray(params.kinds) && !params.kinds.includes('turn') ? [ERROR] : [TURN_END],
    }))
    renderShell('/timeline', rpc)
    await waitFor(() => feed())
    const turns = screen.getByRole('button', { name: 'Turns' })
    expect(turns).toHaveAttribute('aria-pressed', 'true')
    await userEvent.click(turns)
    await waitFor(() =>
      expect(timelineCalls(rpc).at(-1)).toEqual({
        limit: 100,
        kinds: ['subagent', 'cron', 'error', 'approval'],
      }),
    )
    expect(screen.getByRole('button', { name: 'Turns' })).toHaveAttribute('aria-pressed', 'false')
    expect(await screen.findByText('Error: ProviderError')).toBeVisible()
  })

  it('shows every kind again when the last one is turned off', async () => {
    const rpc = timelineRpc(() => ({ events: [TOOL] }))
    renderShell(`/timeline?session=${encodeURIComponent(SESSION)}&kinds=tool`, rpc)
    await waitFor(() => feed())
    expect(timelineCalls(rpc)[0]).toEqual({ limit: 100, sessionKey: SESSION, kinds: ['tool'] })
    await userEvent.click(screen.getByRole('button', { name: 'Tools' }))
    await waitFor(() =>
      expect(timelineCalls(rpc).at(-1)).toEqual({ limit: 100, sessionKey: SESSION }),
    )
    for (const name of ['Turns', 'Tools', 'Compactions']) {
      expect(screen.getByRole('button', { name })).toHaveAttribute('aria-pressed', 'true')
    }
    // The filter changes what is read, not the session's subscription.
    expect(rpc.callsTo('sessions.messages.subscribe')).toHaveLength(1)
    expect(rpc.callsTo('sessions.messages.unsubscribe')).toHaveLength(0)
  })

  it('reads the runtime-wide timeline again when activity, approvals or tasks change', async () => {
    let events = [TURN_END]
    const rpc = timelineRpc(() => ({ events }))
    renderShell('/timeline', rpc)
    await waitFor(() => feed())
    const before = timelineCalls(rpc).length
    events = [APPROVAL, TURN_END]
    act(() => rpc.emit('approval.requested', { id: 'a1' }))
    act(() => rpc.emit('activity.changed', { reasons: ['approval'] }))
    expect(
      await screen.findByText('Waiting for your approval: exec_command', {}, { timeout: 3000 }),
    ).toBeVisible()
    // A burst is read once.
    expect(timelineCalls(rpc).length).toBe(before + 1)
    act(() => rpc.emit('tasks.changed', { reasons: ['finished'] }))
    await waitFor(() => expect(timelineCalls(rpc).length).toBe(before + 2), { timeout: 3000 })
  })

  it('reads one session’s timeline again on its own stream frames only', async () => {
    let events = [TURN_END]
    const rpc = timelineRpc(() => ({ events }))
    renderShell(`/timeline?session=${encodeURIComponent(SESSION)}`, rpc)
    await waitFor(() => feed())
    const before = timelineCalls(rpc).length
    act(() => rpc.emit('session.event.tool_result', { session_key: OTHER }))
    act(() => rpc.emit('session.event.text_delta', { session_key: SESSION }))
    events = [TOOL, TURN_END]
    act(() => rpc.emit('session.event.tool_use_start', { session_key: SESSION }))
    expect(await screen.findByText('exec_command', {}, { timeout: 3000 })).toBeVisible()
    expect(timelineCalls(rpc).length).toBe(before + 1)
  })

  it('shows the empty, refused and unsupported states', async () => {
    const empty = timelineRpc(() => ({ events: [] }))
    const view = renderShell('/timeline', empty)
    expect(await screen.findByText('Nothing has happened yet')).toBeVisible()
    view.unmount()

    resetShellState()
    const refused = shellRpc().handle('activity.timeline', () => {
      throw Object.assign(new RpcError('The activity timeline is the gateway owner’s.'), {
        code: 'activity.operator_required',
      })
    })
    const second = renderShell('/timeline', refused)
    expect(
      await screen.findByText(/This connection is an agent’s/, {}, { timeout: 4000 }),
    ).toBeVisible()
    second.unmount()

    resetShellState()
    const old = shellRpc()
    old.methods = ['sessions.list']
    renderShell('/timeline', old)
    expect(await screen.findByText('Not available on this gateway')).toBeVisible()
  })
})
