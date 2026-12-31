import { describe, expect, it } from 'vitest'
import {
  applyDraft,
  draftPatches,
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
    expect(kept).toEqual({ enabled: null, switches: { files: false }, removed: [], revision: 'r1' })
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
