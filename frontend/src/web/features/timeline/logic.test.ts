import { describe, expect, it } from 'vitest'
import {
  changesSessionTimeline,
  detail,
  flattenPages,
  glyphState,
  groupByDay,
  headline,
  kindsFromSearch,
  readLiveHead,
  spliceLive,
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

describe('live pages', () => {
  /** *n* history events, the latest first, ids `e1`.., ts falling from 1 000 000. */
  const history = (n: number, from = 1, top = 1_000_000) =>
    Array.from({ length: n }, (_, i) =>
      ev({ id: `e${from + i}`, kind: 'turn', ts: top - (from + i) }),
    )
  const page = (events: TimelineEvent[], nextCursor: string | null = 'c') => ({
    events,
    nextCursor,
    truncated: false,
    offset: 0,
  })
  const loaded = (events: TimelineEvent[], size = 100) => ({
    pages: [page(events.slice(0, size)), page(events.slice(size), null)],
    pageParams: [null, 'c100'] as (string | null)[],
  })
  const ids = (data: { pages: { events: TimelineEvent[] }[] }) =>
    flattenPages(
      data.pages.map((p) => ({ ...p, nextCursor: null, truncated: false, offset: 0 })),
    ).map((e) => e.id)

  it('keeps every loaded page when one event is new', async () => {
    const old = loaded(history(150))
    const fresh = page([ev({ id: 'new', kind: 'turn', ts: 2_000_000 }), ...history(99)])
    const head = await readLiveHead(old, fresh, async () => {
      throw new Error('no second read is needed')
    })
    const merged = spliceLive(old, head)
    expect(ids(merged)).toEqual(['new', ...history(150).map((e) => e.id)])
  })

  it('loses no event when a turn that moved up was the old first page’s last', async () => {
    const events = history(150)
    const moved = { ...events[99]!, ts: 2_000_000 }
    const old = loaded(events)
    const fresh = page([moved, ...events.slice(0, 99)])
    const merged = spliceLive(old, await readLiveHead(old, fresh, async () => fresh))
    expect(ids(merged).sort()).toEqual(events.map((e) => e.id).sort())
    expect(ids(merged)[0]).toBe(moved.id)
  })

  it('drops a resolved approval and a row that went away above the fresh page’s end', async () => {
    const events = history(150)
    const gone = events[5]!
    const old = loaded([ev({ id: 'approval:exec:a', kind: 'approval', ts: 1 }), ...events])
    const fresh = page([
      ev({ id: 'new', kind: 'turn', ts: 2_000_000 }),
      ...events.slice(0, 99).filter((e) => e !== gone),
    ])
    const merged = spliceLive(old, await readLiveHead(old, fresh, async () => fresh))
    expect(ids(merged)).not.toContain('approval:exec:a')
    expect(ids(merged)).not.toContain(gone.id)
    expect(ids(merged)).toContain(events[149]!.id)
  })

  it('reads on past more than a page of news, then keeps the loaded pages', async () => {
    const events = history(150)
    const news = Array.from({ length: 120 }, (_, i) =>
      ev({ id: `n${i}`, kind: 'turn', ts: 3_000_000 - i }),
    )
    const all = [...news, ...events]
    const old = loaded(events)
    const asked: string[] = []
    const head = await readLiveHead(old, page(all.slice(0, 100), 'c100'), async (cursor) => {
      asked.push(cursor)
      return page(all.slice(100, 200), 'c200')
    })
    expect(asked).toEqual(['c100'])
    expect(ids(spliceLive(old, head))).toEqual(all.map((e) => e.id))
  })

  it('keeps only the fresh pages when the news outruns as many reads as pages are loaded', async () => {
    const events = history(150)
    const news = Array.from({ length: 300 }, (_, i) =>
      ev({ id: `n${i}`, kind: 'turn', ts: 3_000_000 - i }),
    )
    const old = loaded(events)
    let reads = 0
    const head = await readLiveHead(old, page(news.slice(0, 100), 'c100'), async () => {
      reads += 1
      return page(news.slice(100, 200), 'c200')
    })
    expect(reads).toBe(1) // two pages loaded: one more read at most
    const merged = spliceLive(old, head)
    expect(ids(merged)).toEqual(news.slice(0, 200).map((e) => e.id))
    expect(merged.pages.at(-1)!.nextCursor).toBe('c200')
  })
})

describe('session keys and unnamed tools', () => {
  it('names a hand-typed session key as the gateway does', () => {
    expect(timelineSessionKey(' agent:Main:webchat:owner ')).toBe('agent:main:webchat:owner')
    expect(timelineSessionKey('agent:default:webchat:x')).toBe('agent:main:webchat:x')
    expect(timelineSessionKey(' webchat:default ')).toBe('agent:main:webchat:default')
    expect(timelineSessionKey('subagent:agent:Coder:subagent:x')).toBe(
      'subagent:agent:coder:subagent:x',
    )
    expect(timelineSessionKey(`agent:${'A'.repeat(70)}:webchat:x`)).toBe(
      `agent:${'a'.repeat(64)}:webchat:x`,
    )
    expect(timelineSessionKey('agent:--:webchat:x')).toBe('agent:main:webchat:x')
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
