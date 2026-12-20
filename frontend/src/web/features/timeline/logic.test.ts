import { describe, expect, it } from 'vitest'
import {
  changesSessionTimeline,
  detail,
  flattenPages,
  glyphState,
  groupByDay,
  headline,
  kindsFromSearch,
  mergeFirstPage,
  readPage,
  timelineErrorText,
  timelineParams,
  timelineSessionKey,
  unnamedReasons,
  type TimelineEvent,
} from './logic'

const KEY = 'agent:main:webchat:owner'

function ev(extra: Partial<TimelineEvent> & Pick<TimelineEvent, 'id' | 'kind'>): TimelineEvent {
  return { ts: 1_000, sessionKey: KEY, title: null, state: 'done', ref: {}, ...extra }
}

describe('timeline params', () => {
  it('sends kinds only when narrowed, and the cursor when paging', () => {
    expect(timelineParams(null, ['turn', 'subagent', 'cron', 'error', 'approval'], null)).toEqual({
      limit: 100,
    })
    expect(timelineParams(KEY, ['error', 'tool'], 'c1')).toEqual({
      limit: 100,
      sessionKey: KEY,
      kinds: ['tool', 'error'],
      before: 'c1',
    })
  })

  it('reads kinds from the URL, keeping only the view’s', () => {
    expect(kindsFromSearch('tool,error', null)).toEqual(['error'])
    expect(kindsFromSearch('tool', null)).toEqual(['turn', 'subagent', 'cron', 'error', 'approval'])
    expect(kindsFromSearch('tool,bogus', KEY)).toEqual(['tool'])
    expect(kindsFromSearch(null, KEY)).toHaveLength(7)
  })
})

describe('pages', () => {
  it('reads a partial answer and the gateway clock offset', () => {
    expect(readPage({ events: [], now: 5_000 }, 4_000)).toEqual({
      events: [],
      nextCursor: null,
      truncated: false,
      offset: 1_000,
    })
    expect(readPage(null).events).toEqual([])
  })

  it('shows an event once when two pages repeat it', () => {
    const a = ev({ id: 'a', kind: 'turn' })
    const b = ev({ id: 'b', kind: 'tool' })
    const pages = [
      { events: [a, b], nextCursor: 'c', truncated: false, offset: 0 },
      { events: [b], nextCursor: null, truncated: false, offset: 0 },
    ]
    expect(flattenPages(pages).map((e) => e.id)).toEqual(['a', 'b'])
  })

  it('groups by day in the order given', () => {
    const day = 24 * 3600_000
    const now = new Date(2026, 11, 20, 12).getTime()
    const groups = groupByDay(
      [
        ev({ id: '1', kind: 'turn', ts: now - 1_000 }),
        ev({ id: '2', kind: 'turn', ts: now - 2_000 }),
        ev({ id: '3', kind: 'turn', ts: now - day }),
      ],
      now,
    )
    expect(groups.map((g) => [g.heading, g.events.length])).toEqual([
      ['Today', 2],
      ['Yesterday', 1],
    ])
  })
})

describe('words', () => {
  it('names each kind of event, with a tool or error name only when given', () => {
    expect(headline(ev({ id: 'x', kind: 'turn', ref: { phase: 'start' }, state: 'running' }))).toBe(
      'Turn started',
    )
    expect(headline(ev({ id: 'x', kind: 'cron', ref: { phase: 'end' }, state: 'failed' }))).toBe(
      'Scheduled run failed',
    )
    expect(headline(ev({ id: 'x', kind: 'tool', title: 'exec_command' }))).toBe(
      'Called exec_command',
    )
    expect(headline(ev({ id: 'x', kind: 'tool' }))).toBe('Tool call')
    expect(headline(ev({ id: 'x', kind: 'error' }))).toBe('Error')
    expect(
      headline(ev({ id: 'x', kind: 'subagent', ref: { childSessionKey: 'k', childKind: 'acp' } })),
    ).toBe('Started a coding agent')
    expect(headline(ev({ id: 'x', kind: 'subagent', ref: { childKind: 'subagent' } }))).toBe(
      'Subagent run',
    )
    expect(headline(ev({ id: 'x', kind: 'approval', state: 'needs_you' }))).toBe(
      'Waiting for your approval',
    )
  })

  it('maps states onto the shared glyph', () => {
    expect(glyphState({ state: 'running' })).toBe('working')
    expect(glyphState({ state: 'needs_you' })).toBe('needs_you')
    expect(glyphState({ state: 'cancelled' })).toBe('idle')
  })

  it('details a duration and a compaction', () => {
    expect(
      detail(
        ev({ id: 'x', kind: 'turn', ref: { phase: 'end', durationMs: 61_000, agentId: 'main' } }),
      ),
    ).toEqual(['ran 1m 01s', 'agent main'])
    expect(detail(ev({ id: 'x', kind: 'compaction', ref: { removed: 3 } }))).toEqual([
      '3 messages summarized',
    ])
  })

  it('folds only the stream frames that change a session’s timeline', () => {
    expect(changesSessionTimeline('task.running')).toBe(true)
    expect(changesSessionTimeline('session.event.tool_result')).toBe(true)
    expect(changesSessionTimeline('session.event.text_delta')).toBe(false)
    expect(changesSessionTimeline('sessions.changed')).toBe(false)
  })

  it('says why an agent is refused', () => {
    expect(timelineErrorText({ code: 'activity.operator_required' })).toMatch(/gateway owner/)
    expect(timelineErrorText(new Error('boom'))).toBe('boom')
  })
})

describe('live first page', () => {
  const page = (ids: string[], nextCursor: string | null = 'c') => ({
    events: ids.map((id) => ev({ id, kind: 'turn' })),
    nextCursor,
    truncated: false,
    offset: 0,
  })

  it('keeps the older pages when the fresh page still reaches the old first page', () => {
    const old = { pages: [page(['b', 'c']), page(['d'], null)], pageParams: [null, 'c1'] }
    const merged = mergeFirstPage(old, page(['a', 'b', 'c']))
    expect(merged.pages.map((p) => p.events.map((e) => e.id))).toEqual([['a', 'b', 'c'], ['d']])
    expect(merged.pageParams).toEqual([null, 'c1'])
  })

  it('drops the older pages when more is new than a page holds', () => {
    const old = { pages: [page(['b', 'c']), page(['d'], null)], pageParams: [null, 'c1'] }
    const merged = mergeFirstPage(old, page(['x', 'y']))
    expect(merged.pages.map((p) => p.events.map((e) => e.id))).toEqual([['x', 'y']])
    expect(merged.pageParams).toEqual([null])
  })
})

describe('session keys and unnamed tools', () => {
  it('names a hand-typed session key as the gateway does', () => {
    expect(timelineSessionKey(' agent:Main:webchat:owner ')).toBe('agent:main:webchat:owner')
    expect(timelineSessionKey('agent:default:webchat:x')).toBe('agent:main:webchat:x')
  })

  it('says each reason a tool is unnamed once', () => {
    const unnamed = (reason: 'acp' | 'unregistered') =>
      ev({ id: reason + Math.random(), kind: 'tool', ref: { unnamed: reason } })
    expect(
      unnamedReasons([
        unnamed('unregistered'),
        unnamed('acp'),
        unnamed('acp'),
        ev({ id: 'n', kind: 'tool', title: 'x' }),
      ]),
    ).toEqual(['acp', 'unregistered'])
  })

  it('reads a turn that never started as queued, or as never started', () => {
    expect(headline(ev({ id: 'q', kind: 'turn', state: 'queued', ref: { phase: 'queued' } }))).toBe(
      'Turn queued',
    )
    expect(
      headline(ev({ id: 'w', kind: 'cron', state: 'cancelled', ref: { phase: 'queued' } })),
    ).toBe('Scheduled run never started')
  })
})
