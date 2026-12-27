// Every gateway event name a client listens for must be one the gateway
// actually sends. The registry is `hello-ok.features.events`, mirrored in
// src/agentos/gateway/contract/schema/_events.json (#4334); a listener for a
// name outside it waits forever (#4338: `channel.status`, `chat.done`).
import { readdirSync, readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

// Vitest runs from frontend/, like the *-doc.test.ts files reading ../docs.
const repoRoot = resolve('..')

const registry = JSON.parse(
  readFileSync(join(repoRoot, 'src/agentos/gateway/contract/schema/_events.json'), 'utf8'),
) as { events: string[] }
const sent = new Set(registry.events)

// Names the client's own rpc layer emits locally (connection state, hello,
// sequence gaps) are not gateway events and are never in the registry.
// Derive them from the emitter so a new local signal needs no edit here.
const wsRpc = readFileSync(join(repoRoot, 'frontend/src/lib/ws-rpc.ts'), 'utf8')
const local = new Set(['*', ...[...wsRpc.matchAll(/this\.emit\('(_[^']+)'/g)].map((m) => m[1]!)])

// Listeners known to wait for a name the gateway does not send yet. Each
// entry needs a maintainer decision (register + emit it gateway-side, or
// drop the listener); do not add new names here to silence this test.
const KNOWN_UNSENT: Record<string, string> = {
  // #4338: web channels settings + desktop ChannelsPane invalidate on it.
  // Removing it or adding a gateway emitter is the remaining half of #4338.
  'channel.status': '#4338',
}

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return sourceFiles(path)
    return /\.tsx?$/.test(entry.name) && !entry.name.includes('.test.') ? [path] : []
  })
}

/** Event names one source file listens for, by the shapes clients use. */
function listenedNames(source: string): string[] {
  const names: string[] = []
  const collect = (pattern: RegExp) => {
    for (const match of source.matchAll(pattern)) names.push(match[1]!)
  }
  // rpc.on('name', ...) and rawEvent === 'name' in a wildcard handler.
  collect(/rpc\.on\(\s*'([^']+)'/g)
  collect(/rawEvent === '([^']+)'/g)
  // const FOO_EVENTS = ['a', 'b'] / const EVENTS = [...] fed to rpc.on.
  for (const array of source.matchAll(/(?:const|let) [A-Z_]*EVENTS\s*=\s*\[([^\]]*)\]/g)) {
    for (const literal of array[1]!.matchAll(/'([^']+)'/g)) names.push(literal[1]!)
  }
  // ['a', 'b'].map((event) => rpc.on(event, ...))
  for (const array of source.matchAll(/\[([^\]]*)\]\.map\(\(event\) =>\s*rpc\.on\(event/g)) {
    for (const literal of array[1]!.matchAll(/'([^']+)'/g)) names.push(literal[1]!)
  }
  // A local onEvent('name', ...) adapter that forwards to rpc.on(event, ...).
  if (/const onEvent\s*=/.test(source) && source.includes('rpc.on(event')) {
    collect(/\bonEvent\(\s*'([^']+)'/g)
  }
  return names
}

const files = ['frontend/src', 'desktop/src/renderer/src'].flatMap((root) =>
  sourceFiles(join(repoRoot, root)),
)
const sources = new Map(files.map((file) => [file, readFileSync(file, 'utf8')]))

// `export const CHAT_UNLOCK_CHANGED = 'chat.unlock.changed'` style constants,
// so rpc.on(SOME_CONST, ...) resolves to the name it listens for.
const constants = new Map<string, string>()
for (const source of sources.values()) {
  for (const match of source.matchAll(/(?:export )?const ([A-Z][A-Z0-9_]*) = '([^']+)'/g)) {
    constants.set(match[1]!, match[2]!)
  }
}

const listened = new Map<string, string[]>()
const unresolvable: string[] = []
for (const [file, source] of sources) {
  const where = file.slice(repoRoot.length + 1)
  for (const name of listenedNames(source)) {
    listened.set(name, [...(listened.get(name) ?? []), where])
  }
  // An rpc.on first argument the scan cannot resolve (not a literal, not a
  // known constant, not an `event`/`name` loop variable over an EVENTS array
  // or literal list scanned above) would slip a bad listener past this test.
  for (const match of source.matchAll(/rpc\.on\(\s*([A-Za-z_$][\w$]*)/g)) {
    const arg = match[1]!
    if (arg === 'event' || arg === 'name') continue
    const resolved = constants.get(arg)
    if (resolved === undefined) {
      unresolvable.push(`${arg} (${where})`)
    } else {
      listened.set(resolved, [...(listened.get(resolved) ?? []), where])
    }
  }
}

describe('client event listeners vs the gateway event registry', () => {
  it('finds the listeners it is meant to guard', () => {
    // A scan that silently matches nothing would pass forever.
    expect(listened.size).toBeGreaterThan(30)
    expect(listened.get('session.event.done')).toBeDefined()
    expect(listened.get('channel.status')).toBeDefined()
  })

  it('listens only for events the gateway sends, local signals aside', () => {
    const unsent = [...listened.entries()]
      .filter(([name]) => !sent.has(name) && !local.has(name) && !(name in KNOWN_UNSENT))
      .map(([name, files]) => `${name} (${[...new Set(files)].join(', ')})`)
    expect(unsent).toEqual([])
  })

  it('resolves every rpc.on first argument it scans', () => {
    expect(unresolvable).toEqual([])
    expect(listened.get('chat.unlock.changed')).toBeDefined()
  })

  it('keeps the known-unsent list honest', () => {
    for (const name of Object.keys(KNOWN_UNSENT)) {
      // Still listened for, and still not sent: once either changes, the
      // entry (and this comment) must go instead of rotting here.
      expect(listened.has(name), `${name} no longer listened for`).toBe(true)
      expect(sent.has(name), `${name} is now in the registry`).toBe(false)
    }
  })
})
