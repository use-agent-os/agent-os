import { describe, expect, it } from 'vitest'
import { makeProposal, NOW } from '@/test/setup-proposals'
import {
  diffEntry,
  editTarget,
  hasSensitiveLines,
  flattenValue,
  formatCountdown,
  isEmojiAvatar,
  operationLines,
  teamRoles,
  proposalIdFromToolResult,
  proposalsForSession,
  proposalView,
  riskNotes,
} from './setup-proposals'
import { pendingProposals } from './setup-proposals-store'

describe('proposalView', () => {
  it('counts a pending proposal down and stays pending until it expires', () => {
    const p = makeProposal()
    expect(proposalView(p, NOW)).toMatchObject({ state: 'pending', closed: false })
    expect(proposalView(p, NOW + 60_000).remainingMs).toBe(30 * 60_000 - 60_000)
    expect(proposalView(p, p.expiresAt)).toMatchObject({ state: 'expired', closed: true })
    expect(proposalView(p, p.expiresAt + 5).remainingMs).toBe(0)
  })

  it('reads a stale-revision failure as stale, and other failures as failed with the reason', () => {
    const stale = makeProposal({
      status: 'failed',
      result: { error: { code: 'stale_revision', message: 'config changed' } },
    })
    expect(proposalView(stale, NOW)).toMatchObject({ state: 'stale', reason: 'config changed' })
    const failed = makeProposal({
      status: 'failed',
      result: { error: { code: 'apply_failed', message: 'disk full' } },
    })
    expect(proposalView(failed, NOW)).toMatchObject({ state: 'failed', reason: 'disk full' })
  })

  it('reports restart required only for an applied proposal', () => {
    const applied = makeProposal({ status: 'applied', result: { restartRequired: true } })
    expect(proposalView(applied, NOW).restartRequired).toBe(true)
    const denied = makeProposal({ status: 'denied', result: { reason: 'no thanks' } })
    expect(proposalView(denied, NOW)).toMatchObject({ restartRequired: false, reason: 'no thanks' })
  })
})

describe('formatCountdown', () => {
  it('formats minutes and seconds, never negative', () => {
    expect(formatCountdown(30 * 60_000)).toBe('30:00')
    expect(formatCountdown(61_001)).toBe('1:02')
    expect(formatCountdown(3_723_000)).toBe('1:02:03')
    expect(formatCountdown(-5)).toBe('0:00')
  })
})

describe('the config diff', () => {
  it('shows every set field of a new entry and drops empty ones', () => {
    const entry = diffEntry(makeProposal().changes[0]!)
    expect(entry).toMatchObject({
      section: 'agents',
      subject: 'research-coordinator',
      kind: 'added',
    })
    const keys = entry.lines.map((l) => l.key)
    expect(keys).toContain('subagents.allow_agents')
    expect(keys).not.toContain('model')
    expect(entry.lines.every((l) => l.mark === 'add')).toBe(true)
  })

  it('shows only what moves for an entry that changes, before and after', () => {
    const entry = diffEntry(makeProposal().changes[1]!)
    expect(entry).toMatchObject({ section: 'bindings', kind: 'changed' })
    expect(entry.lines).toEqual([
      { key: 'agent_id', before: 'main', after: 'research-coordinator', mark: 'change' },
    ])
  })

  it('shows everything of a removed entry', () => {
    const entry = diffEntry({ path: 'session_access', before: { visibility: 'all' }, after: null })
    expect(entry.kind).toBe('removed')
    expect(entry.lines).toEqual([{ key: 'visibility', before: 'all', after: null, mark: 'remove' }])
  })

  it('flattens lists of scalars into one line and nested objects into dotted keys', () => {
    expect([...flattenValue({ a: { b: ['x', 'y'], c: 1 }, d: [] })]).toEqual([
      ['a.b', 'x, y'],
      ['a.c', '1'],
    ])
  })
})

describe('operations, risks, edit', () => {
  it('lists each operation with its fields', () => {
    const lines = operationLines(makeProposal().operations)
    expect(lines[0]).toEqual({
      op: 'team.create',
      fields: [{ key: 'prefix', value: 'research', written: true }],
      roles: [],
      texts: [],
    })
    expect(lines[1]!.fields.map((f) => f.key)).toEqual([
      'agent_id',
      'match.channel',
      'match.peer_kind',
      'match.peer_id',
    ])
  })

  it('marks an agent field that is nowhere in the exact changes as not written', () => {
    const [op] = operationLines(
      [{ op: 'agent.create', agent_id: 'scout', name: 'Scout', role: 'researcher', model: 'm' }],
      [{ path: 'agents.scout', before: null, after: { id: 'scout', name: 'Scout', model: 'm' } }],
    )
    expect(Object.fromEntries(op!.fields.map((f) => [f.key, f.written]))).toEqual({
      agent_id: true,
      name: true,
      role: false,
      model: true,
    })
  })

  it("lists a custom team's roles apart, coordinator first, and never as chips", () => {
    const persona = 'Brand-first.\nDecisive.'
    const [op] = operationLines([
      {
        op: 'team.create',
        prefix: 'acme',
        coordinator: 'cmo',
        roles: [
          { id: 'seo', name: 'SEO', skills: ['seo-audit'], avatar: 'https://example.com/a.png' },
          { id: 'cmo', name: 'CMO', persona, model: 'm', avatar: '📣' },
        ],
      },
    ])
    expect(op!.fields).toEqual([
      { key: 'prefix', value: 'acme', written: true },
      { key: 'coordinator', value: 'cmo', written: true },
    ])
    expect(op!.roles.map((r) => [r.id, r.lead])).toEqual([
      ['cmo', true],
      ['seo', false],
    ])
    expect(op!.roles[0]).toMatchObject({ name: 'CMO', persona, model: 'm', avatar: '📣' })
    expect(op!.roles[1]).toMatchObject({ skills: ['seo-audit'], persona: null })
    expect(isEmojiAvatar('📣')).toBe(true)
    expect(isEmojiAvatar('https://example.com/a.png')).toBe(false)
    for (const emoji of [
      '🛠️',
      '1\ufe0f\u20e3',
      '#\ufe0f\u20e3',
      '👍🏽',
      '👩\u200d💻',
      '🇫🇷',
      '©️',
      '‼️',
    ]) {
      expect(isEmojiAvatar(emoji)).toBe(true)
    }
    for (const text of [
      'Привет',
      '\u202e\u202e',
      '📣\u2028é',
      '📣\u0085',
      '📣 📣',
      '\u200b📣',
      '\u200d\ufe0f',
      '1\u20e3a',
      '1',
      '📣'.repeat(9),
      '',
      // Tags spelling "hi" after a pictograph: invisible text, not a flag.
      '📣\u{e0068}\u{e0069}',
      '\u{1f3f4}\u{e0067}\u{e0062}',
      '⃣',
      '📣⃣',
      '️📣',
    ]) {
      expect(isEmojiAvatar(text)).toBe(false)
    }
    // Scotland: the black flag, tags "gbsct", the cancel tag.
    expect(isEmojiAvatar('\u{1f3f4}\u{e0067}\u{e0062}\u{e0073}\u{e0063}\u{e0074}\u{e007f}')).toBe(
      true,
    )
    // Without a coordinator named, the first role leads.
    const [first] = teamRoles({ op: 'team.create', roles: [{ id: 'a' }, { id: 'b' }] })
    expect(first).toMatchObject({ id: 'a', name: 'a', lead: true })
    expect(teamRoles({ op: 'team.create', prefix: 'x' })).toEqual([])
  })

  it("keeps an agent.persona.set's persona and instructions out of the chips, in full", () => {
    const [op] = operationLines([
      { op: 'agent.persona.set', agent_id: 'ops', persona: 'Dry humour.', overwrite: true },
    ])
    expect(op!.fields.map((f) => f.key)).toEqual(['agent_id', 'overwrite'])
    expect(op!.texts).toEqual([{ key: 'persona', text: 'Dry humour.' }])
  })

  it('finds sensitive settings in a diff block, not harmless ones', () => {
    const entry = (after: unknown) => diffEntry({ path: 'agents.a', before: null, after })
    expect(hasSensitiveLines(entry({ tools: ['bash'] }))).toBe(true)
    expect(hasSensitiveLines(entry({ subagents: { allow_agents: ['*'] } }))).toBe(true)
    expect(hasSensitiveLines(entry({ workspace: '/w', skills: ['x'], model: 'm' }))).toBe(true)
    expect(hasSensitiveLines(entry({ name: 'A', description: 'd', enabled: true }))).toBe(false)
  })

  it('passes the risks the gateway computed and nothing else', () => {
    expect(riskNotes(makeProposal({ risks: ['a', ' ', 'b'] }))).toEqual(['a', 'b'])
  })

  it('offers Edit only where a form exists: agent.create', () => {
    expect(editTarget(makeProposal())).toBeNull()
    const p = makeProposal({
      operations: [
        { op: 'agent.create', agent_id: 'scout', name: 'Scout', role: 'researcher', model: 'm' },
      ],
    })
    expect(editTarget(p)).toEqual({
      agentId: 'scout',
      name: 'Scout',
      description: '',
      notCarried: ['role', 'model'],
    })
  })

  it('offers no Edit when the request has another operation, or a description to lose', () => {
    const create = { op: 'agent.create', agent_id: 'scout', name: 'Scout' }
    expect(
      editTarget(makeProposal({ operations: [create, { op: 'binding.add', agent_id: 'scout' }] })),
    ).toBeNull()
    expect(
      editTarget(makeProposal({ operations: [{ op: 'agent.set', agent_id: 'x' }] })),
    ).toBeNull()
    expect(
      editTarget(makeProposal({ operations: [{ ...create, description: 'd', tools: ['bash'] }] }))
        ?.notCarried,
    ).toEqual(['description', 'tools'])
  })
})

describe('lookups', () => {
  it('finds the proposals of a session, oldest first', () => {
    const a = makeProposal({ id: 'a', createdAt: 2 })
    const b = makeProposal({ id: 'b', createdAt: 1 })
    const other = makeProposal({
      id: 'c',
      requester: { agentId: 'x', sessionKey: 'agent:x:1', callerKind: null },
    })
    const items = { a, b, c: other }
    expect(proposalsForSession(items, 'agent:main:web-1').map((p) => p.id)).toEqual(['b', 'a'])
  })

  it('counts only pending, unexpired proposals as waiting', () => {
    const items = {
      p: makeProposal({ id: 'p' }),
      gone: makeProposal({ id: 'gone', expiresAt: NOW - 1 }),
      done: makeProposal({ id: 'done', status: 'applied' }),
    }
    expect(pendingProposals(items, NOW).map((p) => p.id)).toEqual(['p'])
  })

  it('reads the proposal id from a propose_setup result, string or object, and refuses odd ids', () => {
    expect(proposalIdFromToolResult('{"proposal_id":"sp_ab12","status":"pending"}')).toBe('sp_ab12')
    expect(proposalIdFromToolResult({ proposal_id: 'sp_x' })).toBe('sp_x')
    expect(proposalIdFromToolResult('{"proposal_id":"../x y"}')).toBeNull()
    expect(proposalIdFromToolResult('not json')).toBeNull()
  })
})
