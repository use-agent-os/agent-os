import { describe, expect, it } from 'vitest'
import { createServerDraft } from '@/views/mcp/logic'
import {
  applyDraft,
  draftPatches,
  draftProblem,
  editFromForm,
  EMPTY_DRAFT,
  followUps,
  hasDuplicateNames,
  isDirty,
  pruneDraft,
  savedSettings,
  serverState,
  serverTarget,
  toolRows,
  type McpServer,
  type McpSettings,
} from './logic'
import { checkMore, moreOf } from './more'

const FILES = {
  name: 'files',
  enabled: true,
  transport: 'stdio',
  command: 'npx',
  args: ['-y', 'server', '/a folder', '--key=abc'],
  cwd: '/srv',
  env: { API_TOKEN: '[redacted]' },
  url: null,
  headers: {},
  oauth: false,
  tool_timeout_seconds: 30,
  tool_filter: { include: ['read_*'], exclude: ['read_secret'] },
  defer_loading: 'auto',
} as McpServer
const DOCS = {
  ...FILES,
  name: 'docs',
  enabled: false,
  transport: 'streamable_http',
  command: null,
  args: [],
  url: 'https://user:pw@mcp.example.com/mcp?key=abc',
  oauth: true,
} as McpServer
const SAVED: McpSettings = { enabled: true, servers: [FILES, DOCS] }

describe('the staged draft', () => {
  it('reads the saved settings, and none from a snapshot without them', () => {
    expect(savedSettings({ config: { mcp: SAVED } as never })).toEqual(SAVED)
    expect(savedSettings({ config: {} })).toEqual({ enabled: false, servers: [] })
  })

  it('writes every entry as it was read but for the switch that changed', () => {
    const draft = { ...EMPTY_DRAFT, switches: { files: false } }
    expect(draftPatches(SAVED, draft)).toEqual({
      'mcp.servers': [{ ...FILES, enabled: false }, DOCS],
    })
    expect(draftPatches(SAVED, { ...EMPTY_DRAFT, enabled: false })).toEqual({
      'mcp.enabled': false,
    })
    expect(draftPatches(SAVED, { ...EMPTY_DRAFT, removed: ['files'] })).toEqual({
      'mcp.servers': [DOCS],
    })
  })

  it('drops what the saved settings already have, and servers that are gone', () => {
    const same = { ...EMPTY_DRAFT, enabled: true, switches: { files: true, gone: false } }
    expect(pruneDraft(SAVED, { ...same, removed: ['gone'], revision: 'r1' })).toBe(EMPTY_DRAFT)
    expect(isDirty(EMPTY_DRAFT)).toBe(false)
    const kept = pruneDraft(SAVED, { ...same, switches: { files: false }, revision: 'r1' })
    expect(kept).toEqual({ ...EMPTY_DRAFT, switches: { files: false }, revision: 'r1' })
  })

  it('keeps what someone else changed since', () => {
    const newer = { enabled: true, servers: [{ ...FILES, args: ['new'] }, DOCS] }
    const next = applyDraft(newer, { ...EMPTY_DRAFT, switches: { docs: true } })
    expect(next.servers).toEqual([
      { ...FILES, args: ['new'] },
      { ...DOCS, enabled: true },
    ])
  })

  it('asks the running gateway only for the difference', () => {
    const plan = (draft: object) => followUps(SAVED, { ...EMPTY_DRAFT, ...draft })
    expect(plan({ switches: { files: false, docs: true } })).toEqual({
      disconnect: ['files'],
      connect: ['docs'],
      forget: {},
    })
    expect(plan({ enabled: false })).toEqual({
      disconnect: ['files'],
      connect: [],
      forget: {},
    })
    expect(plan({ removed: ['docs'] })).toEqual({
      disconnect: ['docs'],
      connect: [],
      forget: { docs: DOCS.url },
    })
    expect(followUps({ ...SAVED, enabled: false }, { ...EMPTY_DRAFT, enabled: true })).toEqual({
      disconnect: [],
      connect: ['files'],
      forget: {},
    })
  })

  it('knows when a name does not tell two servers apart', () => {
    expect(hasDuplicateNames(SAVED.servers)).toBe(false)
    expect(hasDuplicateNames([FILES, { ...DOCS, name: 'files' }])).toBe(true)
  })
})

describe('a server from the form', () => {
  const form = (server: McpServer, change: object = {}) => ({
    ...createServerDraft({ ...server, originalName: server.name }),
    ...change,
  })
  const extra = { ...FILES, connect_timeout_seconds: 20, from_later: { a: 1 } } as McpServer

  it('changes nothing when it is applied as it was opened', () => {
    for (const server of [FILES, DOCS, extra]) expect(editFromForm(form(server))).toEqual({})
  })

  it('leaves the fields it has on its own alone too, however they were written', () => {
    const odd = {
      ...FILES,
      cwd: ' ~/work ',
      connect_timeout_seconds: 0.5,
      tool_filter: { include: [' a ', ''], exclude: ['b'] },
    } as McpServer
    expect(editFromForm(form(odd), moreOf(odd))).toEqual({})
    expect(checkMore(moreOf({ ...odd, connect_timeout_seconds: 900 }), form(odd))).toMatchObject({
      connectTimeout: expect.any(String),
    })
    const long = { ...odd, connect_timeout_seconds: 900 }
    expect(checkMore(moreOf(long), form(long))).toEqual({})
    expect(editFromForm(form(FILES), { ...moreOf(FILES), env: '{ }' })).toEqual({ env: {} })
  })

  it('changes one list of a filter without undoing a change to the other', () => {
    const before = { ...FILES, tool_filter: { include: [], exclude: ['write'] } }
    const more = { ...moreOf(before), include: 'read' }
    const edits = { files: editFromForm(form(before), more) }
    expect(edits.files).toEqual({ tool_filter: { include: ['read'] } })
    const newer = { ...before, tool_filter: { include: [], exclude: ['write', 'delete'] } }
    const draft = { ...EMPTY_DRAFT, edits }
    expect(applyDraft({ enabled: true, servers: [newer] }, draft).servers[0]!.tool_filter).toEqual({
      include: ['read'],
      exclude: ['write', 'delete'],
    })
    // Dropped once the saved entry has that list, whatever its other one is.
    const done = { ...newer, tool_filter: { ...newer.tool_filter, include: ['read'] } }
    expect(pruneDraft({ enabled: true, servers: [done] }, draft)).toBe(EMPTY_DRAFT)
  })

  it('refuses an environment that is not names with text', () => {
    const problem = (env: string) => checkMore({ ...moreOf(FILES), env }, form(FILES)).env
    for (const bad of ['[]', '{', 'null', '{"A": 1}', '{"A=B": "x"}', '{"": "x"}']) {
      expect(problem(bad)).toEqual(expect.any(String))
    }
    expect(problem('{"A": "1"}')).toBeUndefined()
    expect(problem('')).toBeUndefined()
  })

  it('writes the changed field and every other one as it was read', () => {
    const edits = { files: editFromForm(form(extra, { command: 'bunx' })) }
    expect(edits.files).toEqual({ command: 'bunx' })
    const saved = { enabled: true, servers: [extra, DOCS] }
    expect(draftPatches(saved, { ...EMPTY_DRAFT, edits })).toEqual({
      'mcp.servers': [{ ...extra, command: 'bunx' }, DOCS],
    })
  })

  it('goes on top of what someone else changed since, and of its own switch', () => {
    const edits = { files: editFromForm(form(FILES, { timeout: '60' })) }
    const newer = { enabled: true, servers: [{ ...FILES, args: ['new'] }, DOCS] }
    const draft = { ...EMPTY_DRAFT, edits, switches: { files: false } }
    expect(applyDraft(newer, draft).servers[0]).toEqual({
      ...FILES,
      args: ['new'],
      enabled: false,
      tool_timeout_seconds: 60,
    })
  })

  it('is dropped once the saved settings have it, or no longer have the server', () => {
    const edits = { files: { command: 'npx' }, gone: { command: 'x' } }
    expect(pruneDraft(SAVED, { ...EMPTY_DRAFT, edits, revision: 'r1' })).toBe(EMPTY_DRAFT)
    const both = { ...EMPTY_DRAFT, edits: { docs: { name: 'x' } }, removed: ['docs'] }
    expect(pruneDraft(SAVED, both).edits).toEqual({})
  })

  it('is not renamed in the save that removes another server', () => {
    const rename = { ...EMPTY_DRAFT, edits: { files: { name: 'disk' } } }
    expect(draftProblem(SAVED, rename)).toBeNull()
    expect(draftProblem(SAVED, { ...rename, removed: ['docs'] })).toBe('mixed')
    const change = { ...EMPTY_DRAFT, edits: { files: { command: 'x' } }, removed: ['docs'] }
    expect(draftProblem(SAVED, change)).toBeNull()
  })

  it('takes no name that a saved server has, nor one twice', () => {
    const swap = { files: { name: 'docs' }, docs: { name: 'files' } }
    expect(draftProblem(SAVED, { ...EMPTY_DRAFT, edits: swap })).toBe('name')
    const added = [{ ...FILES, name: 'disk' }]
    expect(draftProblem(SAVED, { ...EMPTY_DRAFT, added })).toBeNull()
    expect(draftProblem(SAVED, { ...EMPTY_DRAFT, added, edits: { files: { name: 'disk' } } })).toBe(
      'name',
    )
    expect(draftProblem(SAVED, { ...EMPTY_DRAFT, added: [FILES], removed: ['files'] })).toBe('name')
  })

  it('replaces the connection of an enabled one, under its new name if it has one', () => {
    const plan = (draft: object) => followUps(SAVED, { ...EMPTY_DRAFT, ...draft })
    expect(plan({ edits: { files: { command: 'x' } } })).toEqual({
      disconnect: ['files'],
      connect: ['files'],
      forget: {},
    })
    expect(plan({ edits: { files: { name: 'disk' } } })).toEqual({
      disconnect: ['files'],
      connect: ['disk'],
      forget: {},
    })
    expect(plan({ edits: { docs: { url: 'https://x.example' } } })).toEqual({
      disconnect: ['docs'],
      connect: [],
      forget: { docs: DOCS.url },
    })
    expect(plan({ edits: { docs: { name: 'manual' } } })).toMatchObject({
      forget: { docs: DOCS.url },
    })
    expect(plan({ edits: { docs: { tool_timeout_seconds: 5 } } })).toMatchObject({ forget: {} })
    expect(plan({ added: [{ ...FILES, name: 'disk' }] })).toEqual({
      disconnect: [],
      connect: ['disk'],
      forget: {},
    })
  })
})

describe('what a row says', () => {
  const live = { runtimeOn: true, statusKnown: true }
  it('tells disabled, paused and disconnected for now apart', () => {
    expect(serverState(FILES, { name: 'files' }, live)).toBe('disconnected')
    expect(serverState({ ...FILES, enabled: false }, { name: 'files' }, live)).toBe('disabled')
    expect(serverState(FILES, undefined, { ...live, runtimeOn: false })).toBe('paused')
    expect(serverState(FILES, undefined, { ...live, statusKnown: false })).toBe('unknown')
    expect(serverState(FILES, { name: 'files', connected: true }, live)).toBe('connected')
    expect(serverState(FILES, { name: 'files', retry: { attempts: 1 } }, live)).toBe('retrying')
    expect(serverState({ ...DOCS, enabled: true }, { name: 'docs' }, live)).toBe('signIn')
  })

  it('shows no argument, query or credential', () => {
    expect(serverTarget(FILES)).toEqual({ text: 'npx', args: 4 })
    expect(serverTarget(DOCS)).toEqual({ text: 'https://mcp.example.com/mcp', args: 0 })
    expect(serverTarget({ ...DOCS, url: null })).toBeNull()
  })

  it('lists the tools with the names the server gives them', () => {
    expect(
      toolRows({ name: 'x', tools: ['mcp_x_b', 'mcp_a'], toolMap: { mcp_x_b: 'b', mcp_a: 'a' } }),
    ).toEqual([
      { name: 'mcp_a', original: 'a' },
      { name: 'mcp_x_b', original: 'b' },
    ])
    expect(toolRows(undefined)).toEqual([])
  })
})
