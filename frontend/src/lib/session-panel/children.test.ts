import { describe, expect, it } from 'vitest'
import type { ListedSession } from './session-rows'
import {
  childDurationMs,
  childFromSessionRow,
  childFromWire,
  childrenFromSessionList,
  statusNoteOf,
  SUBAGENT_STATUSES,
  subagentStatus,
} from './children'
import { formatDuration } from './duration'

describe('formatDuration', () => {
  it('reads seconds, minutes, hours and days the way a row has room for', () => {
    expect(formatDuration(0)).toBe('0s')
    expect(formatDuration(999)).toBe('0s')
    expect(formatDuration(48_000)).toBe('48s')
    expect(formatDuration(59_999)).toBe('59s')
    expect(formatDuration(60_000)).toBe('1m 00s')
    expect(formatDuration(133_000)).toBe('2m 13s')
    expect(formatDuration(3_599_000)).toBe('59m 59s')
    expect(formatDuration(3_600_000)).toBe('1h 00m')
    expect(formatDuration(3_840_000)).toBe('1h 04m')
    expect(formatDuration(26 * 3_600_000 + 5 * 60_000)).toBe('1d 02h')
  })

  it('never shows a negative or broken value', () => {
    expect(formatDuration(-5_000)).toBe('0s')
    expect(formatDuration(Number.NaN)).toBe('0s')
    expect(formatDuration(Number.POSITIVE_INFINITY)).toBe('0s')
  })
})

describe('subagent status mapping', () => {
  it('folds task and session states into the five a row shows', () => {
    expect(SUBAGENT_STATUSES).toEqual(['queued', 'running', 'done', 'failed', 'cancelled'])
    const cases: Record<string, string> = {
      queued: 'queued',
      running: 'running',
      done: 'done',
      succeeded: 'done',
      idle: 'done',
      failed: 'failed',
      timeout: 'failed',
      abandoned: 'failed',
      blocked: 'failed',
      interrupted: 'failed',
      cancelled: 'cancelled',
      killed: 'cancelled',
      RUNNING: 'running',
    }
    for (const [raw, status] of Object.entries(cases)) expect(subagentStatus(raw)).toBe(status)
    expect(subagentStatus(undefined)).toBe('done')
    expect(subagentStatus('something-new')).toBe('failed')
  })

  it('keeps a blocked run (a request hook refused it) as the detail', () => {
    const child = childFromWire({
      key: 'agent:researcher:subagent:b10cked0',
      status: 'failed',
      task_status: 'blocked',
    })
    expect([child.status, child.detail]).toEqual(['failed', 'blocked'])
    // A gateway that sends only the task's own status folds the same way.
    expect(subagentStatus('blocked')).toBe('failed')
  })

  it('maps a sessions.children row, keeping a timeout as the detail', () => {
    const child = childFromWire({
      key: 'agent:researcher:subagent:a1b2c3d4',
      agent_id: 'researcher',
      agent_name: 'Researcher',
      duration_ms: 133_000,
      label: 'Survey the open issues about flaky CI and list the top three causes',
      status: 'failed',
      task_status: 'timeout',
      created_at: 1796014000000,
      started_at: 1796014010000,
      ended_at: 1796014143000,
    })
    expect(child).toEqual({
      key: 'agent:researcher:subagent:a1b2c3d4',
      agentId: 'researcher',
      agentName: 'Researcher',
      label: 'Survey the open issues about flaky CI and list the top three causes',
      status: 'failed',
      detail: 'timeout',
      createdAt: 1796014000000,
      startedAt: 1796014010000,
      endedAt: 1796014143000,
      durationMs: 133_000,
    })
    // Tool calls the child was refused ride along; a row without any has no key.
    expect(
      childFromWire({
        key: 'agent:main:subagent:y',
        status: 'done',
        blocked_tools: [{ tool: 'write_file', reason: 'unattended' }, { reason: 'no tool' }],
      }).refused,
    ).toEqual([{ tool: 'write_file', reason: 'unattended' }])
    expect(childFromWire({ key: 'agent:main:subagent:x', status: 'done' }).label).toBe(
      'subagent · x',
    )
  })
})

describe('children from the session list (older gateway)', () => {
  const PARENT = 'agent:main:webchat:demo'
  const rows = [
    { key: PARENT, display_name: 'Parent' },
    {
      key: 'agent:main:subagent:b',
      parent_session_key: PARENT,
      origin: { kind: 'subagent', task: '\n  Run the benchmark   suite\nwith every flag' },
      active_task: { status: 'running', created_at: 2_000, started_at: 2_500 },
    },
    {
      key: 'agent:main:subagent:a',
      parent_session_key: PARENT,
      display_name: 'Index migration',
      last_task: { status: 'timeout', created_at: 1_000, started_at: 1_100, finished_at: 9_100 },
    },
    { key: 'agent:main:subagent:other', parent_session_key: 'agent:main:webchat:else' },
  ] as ListedSession[]

  it('keeps this parent’s rows in spawn order with the gateway’s label rule', () => {
    const children = childrenFromSessionList(rows, PARENT)
    expect(children.map((c) => c.key)).toEqual(['agent:main:subagent:a', 'agent:main:subagent:b'])
    expect(children[0]).toMatchObject({
      label: 'Index migration',
      status: 'failed',
      detail: 'timeout',
      startedAt: 1_100_000,
      endedAt: 9_100_000,
    })
    expect(children[1]).toMatchObject({
      label: 'Run the benchmark suite',
      status: 'running',
      endedAt: null,
    })
  })

  it('reads a child without a task row by its session status, as the gateway and the inbox do', () => {
    const of = (status: string) =>
      childFromSessionRow({ key: 'agent:main:subagent:x', status }).status
    // A child that timed out is failed in the tree as in the inbox, never done.
    expect(of('timeout')).toBe('failed')
    expect(of('failed')).toBe('failed')
    expect(of('killed')).toBe('cancelled')
    expect(of('done')).toBe('done')
    expect(of('running')).toBe('running')
    // A task row wins over the session row, as in sessions.children.
    expect(
      childFromSessionRow({
        key: 'agent:main:subagent:x',
        status: 'done',
        last_task: { status: 'failed' },
      }).status,
    ).toBe('failed')
  })

  it('clips a long first task line to 80 characters', () => {
    const label = childFromSessionRow({
      key: 'agent:main:subagent:long',
      origin: { task: 'x'.repeat(200) },
    }).label
    expect(label).toHaveLength(80)
    expect(label.endsWith('…')).toBe(true)
  })
})

describe('childDurationMs', () => {
  const base = {
    key: 'k',
    agentId: 'main',
    agentName: null,
    durationMs: null,
    label: 'l',
    detail: null,
    createdAt: 1_000,
    startedAt: 2_000,
    endedAt: 50_000,
  }

  it('runs to now while running, stops at the end, and is empty while queued', () => {
    expect(childDurationMs({ ...base, status: 'running', endedAt: null }, 10_000)).toBe(8_000)
    expect(childDurationMs({ ...base, status: 'done' }, 999_999)).toBe(48_000)
    expect(childDurationMs({ ...base, status: 'failed' }, 999_999)).toBe(48_000)
    expect(childDurationMs({ ...base, status: 'cancelled', endedAt: null }, 9)).toBeNull()
    expect(childDurationMs({ ...base, status: 'queued' }, 10_000)).toBeNull()
  })

  it('prefers the gateway’s duration for a finished child and ticks a running one', () => {
    expect(childDurationMs({ ...base, status: 'done', durationMs: 61_000 }, 999_999)).toBe(61_000)
    expect(
      childDurationMs({ ...base, status: 'running', endedAt: null, durationMs: 5 }, 12_000),
    ).toBe(10_000)
  })

  it('strips bidi controls from a label and an agent name', () => {
    const child = childFromWire({
      key: 'agent:main:subagent:x',
      label: 'invoice\u202Efdp.exe\u2066',
      agent_name: '\u202EEvil',
    })
    expect(child.label).toBe('invoicefdp.exe')
    expect(child.agentName).toBe('Evil')
  })

  it('counts from the creation time when the start is unknown', () => {
    expect(childDurationMs({ ...base, status: 'done', startedAt: null }, 0)).toBe(49_000)
  })
})

describe('statusNoteOf', () => {
  it('keeps a known phase and one line of plain text', () => {
    expect(
      statusNoteOf({ phase: 'in_review', note: '  two\nlines\u2028here\u202e ', updated_at: 5 }),
    ).toEqual({ phase: 'in_review', note: 'two lines here', updatedAt: 5 })
  })

  it('drops an unknown phase or a note that is not text', () => {
    expect(statusNoteOf({ phase: 'sleeping', note: 'x' })).toBeNull()
    expect(statusNoteOf({ phase: 'working', note: 42 })).toBeNull()
    expect(statusNoteOf(null)).toBeNull()
    expect(statusNoteOf('working')).toBeNull()
  })

  it('caps the note at 280 characters', () => {
    expect(statusNoteOf({ phase: 'working', note: 'x'.repeat(400) })?.note).toHaveLength(280)
  })

  it('rides on a child from either source', () => {
    const wire = { phase: 'done', note: 'finished', updated_at: null }
    expect(childFromWire({ key: 'agent:main:subagent:a', status_note: wire }).statusNote).toEqual({
      phase: 'done',
      note: 'finished',
      updatedAt: null,
    })
    expect(childFromWire({ key: 'agent:main:subagent:a' }).statusNote).toBeUndefined()
  })
})
