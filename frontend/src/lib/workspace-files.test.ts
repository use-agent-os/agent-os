import { describe, expect, it } from 'vitest'
import {
  ancestors,
  baseName,
  failureKind,
  filterEntries,
  formatBytes,
  normalizeEntry,
  normalizeListing,
  normalizeRead,
  normalizeTicket,
  parentPath,
  relativeLinkTarget,
  ticketUsable,
  type FileEntry,
} from './workspace-files'

describe('workspace files on the wire', () => {
  it('keeps an entry only when its path is its name under the folder', () => {
    expect(normalizeEntry({ name: 'a.md', path: 'docs/a.md', type: 'file' }, 'docs')).toMatchObject(
      {
        path: 'docs/a.md',
        openable: false,
      },
    )
    expect(normalizeEntry({ name: 'a.md', path: '../a.md', type: 'file' }, 'docs')).toBeNull()
    expect(normalizeEntry({ name: 'x/y', path: 'x/y', type: 'file' }, '')).toBeNull()
    expect(normalizeEntry({ name: 'a', path: 'a', type: 'device' }, '')).toBeNull()
    expect(normalizeEntry(null, '')).toBeNull()
  })

  it('normalizes a listing and a read', () => {
    const listing = normalizeListing(
      { entries: [{ name: 'a', path: 'a', type: 'directory', openable: true }, 7], exists: false },
      '',
    )
    expect(listing.entries).toHaveLength(1)
    expect(listing.exists).toBe(false)
    const read = normalizeRead({ kind: 'weird', size: -3, content: 5 }, 'docs/a.bin')
    expect(read).toMatchObject({ name: 'a.bin', kind: 'other', size: 0, content: '' })
  })

  it('accepts only the gateway ticket route as a download URL', () => {
    expect(normalizeTicket({ url: '/api/v1/artifacts/download/conn-1/abc_DEF-1' })?.url).toBe(
      '/api/v1/artifacts/download/conn-1/abc_DEF-1',
    )
    expect(normalizeTicket({ url: 'https://evil.test/x' })).toBeNull()
    expect(normalizeTicket({ url: '/api/v1/artifacts/download/c/../../x' })).toBeNull()
    expect(normalizeTicket({ url: 'javascript:alert(1)' })).toBeNull()
  })

  it('reads how long a ticket lives, and renews it a minute before its end', () => {
    const url = '/api/v1/artifacts/download/conn-1/abc'
    const ticket = normalizeTicket({ url, ttlSeconds: 300, expiresAt: 1 })!
    expect(ticket.ttlMs).toBe(300_000)
    expect(ticketUsable(ticket, 1_000, 1_000 + 239_000)).toBe(true)
    expect(ticketUsable(ticket, 1_000, 1_000 + 240_000)).toBe(false)
    expect(ticketUsable(ticket, 1_000, 1_000 + 900_000)).toBe(false)
    // An older gateway says nothing: its five minutes are assumed.
    const unsaid = normalizeTicket({ url })!
    expect(unsaid.ttlMs).toBeNull()
    expect(ticketUsable(unsaid, 0, 239_000)).toBe(true)
    expect(ticketUsable(unsaid, 0, 241_000)).toBe(false)
    const short = normalizeTicket({ url, ttlSeconds: 30 })!
    expect(ticketUsable(short, 0, 0)).toBe(false)
  })

  it('maps refusals to what the UI says', () => {
    expect(failureKind({ code: 'METHOD_NOT_FOUND' })).toBe('outdated')
    expect(failureKind({ details: { code: 'workspace.denied' } })).toBe('denied')
    expect(failureKind({ details: { code: 'workspace.not_a_file' } })).toBe('not_found')
    expect(failureKind(new Error('boom'))).toBe('failed')
  })
})

// Cases the desktop app's own copy of these functions tested before it was
// folded into this module.
describe('workspace files on the wire, edge cases', () => {
  it('drops entries whose path leaves the folder or that carry no name', () => {
    const raw = { name: 'a.md', type: 'file', openable: true }
    expect(normalizeEntry({ ...raw, path: '/etc/a.md' }, 'docs')).toBeNull()
    expect(normalizeEntry({ ...raw, name: '', path: 'docs/' }, 'docs')).toBeNull()
    expect(normalizeEntry({ name: 'a', path: 'a', type: 'symlink' }, '')?.openable).toBe(false)
    expect(
      normalizeEntry(
        {
          name: 'a.md',
          path: 'docs/a.md',
          type: 'file',
          kind: 'markdown',
          size: 3,
          openable: true,
        },
        'docs',
      ),
    ).toMatchObject({ kind: 'markdown', size: 3, openable: true })
  })

  it('tolerates a malformed listing and keeps the reported total', () => {
    expect(normalizeListing(null, '')).toEqual({
      path: '',
      entries: [],
      truncated: false,
      total: 0,
      exists: true,
    })
    expect(
      normalizeListing(
        { entries: [{ name: 'a', path: 'a', type: 'directory', openable: true }], total: 9 },
        '',
      ).total,
    ).toBe(9)
  })

  it('never treats a missing flag as previewable', () => {
    expect(normalizeRead({ content: 'x', kind: 'nonsense' }, 'a/b.txt')).toMatchObject({
      previewable: false,
      kind: 'other',
      name: 'b.txt',
      content: 'x',
    })
  })

  it('refuses every ticket URL that is not the gateway route', () => {
    for (const url of [
      '//evil.example/api/v1/artifacts/download/c/t',
      '/api/v1/artifacts/download/c/t?next=https://evil.example',
      '',
    ]) {
      expect(normalizeTicket({ url })).toBeNull()
    }
  })

  it('maps every refusal kind', () => {
    expect(failureKind({ details: { code: 'workspace.unsafe' } })).toBe('unsafe')
    expect(failureKind({ details: { code: 'workspace.not_found' } })).toBe('not_found')
    expect(failureKind({ details: { code: 'workspace.too_large' } })).toBe('too_large')
    expect(failureKind({ details: { code: 'workspace.invalid_path' } })).toBe('unsupported')
    expect(failureKind(null)).toBe('failed')
  })
})

describe('workspace file helpers', () => {
  it('names a file', () => {
    expect(baseName('a/b/c.md')).toBe('c.md')
    expect(baseName('c.md')).toBe('c.md')
    expect(ancestors('c.md')).toEqual([])
  })

  it('matches names case-insensitively', () => {
    const entries = [
      { name: 'memory', path: 'memory', type: 'directory', openable: true },
      { name: 'MEMORY.md', path: 'MEMORY.md', type: 'file', openable: true },
      { name: 'notes.txt', path: 'notes.txt', type: 'file', openable: true },
    ] as FileEntry[]
    expect(filterEntries(entries, 'mem', new Set()).map((e) => e.path)).toEqual([
      'memory',
      'MEMORY.md',
    ])
  })

  it('formats sizes at the edges', () => {
    expect(formatBytes(1023)).toBe('1023 B')
    expect(formatBytes(-1)).toBe('')
  })

  it('walks paths', () => {
    expect(parentPath('a/b/c.md')).toBe('a/b')
    expect(parentPath('c.md')).toBe('')
    expect(ancestors('a/b/c.md')).toEqual(['a', 'a/b'])
  })

  it('filters names and keeps open folders', () => {
    const entries = [
      { name: 'docs', path: 'docs', type: 'directory', openable: true },
      { name: 'src', path: 'src', type: 'directory', openable: true },
      { name: 'Report.md', path: 'Report.md', type: 'file', openable: true },
    ] as FileEntry[]
    expect(filterEntries(entries, 'rep', new Set(['src'])).map((e) => e.name)).toEqual([
      'src',
      'Report.md',
    ])
    expect(filterEntries(entries, '  ', new Set())).toHaveLength(3)
  })

  it('formats sizes', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(1536)).toBe('1.5 KB')
    expect(formatBytes(20 * 1024 * 1024)).toBe('20 MB')
    expect(formatBytes(undefined)).toBe('')
  })
})

describe('relative Markdown links', () => {
  it('resolves a link against the folder of the document', () => {
    expect(relativeLinkTarget('docs/index.md', './setup.md')).toBe('docs/setup.md')
    expect(relativeLinkTarget('docs/index.md', 'setup.md')).toBe('docs/setup.md')
    expect(relativeLinkTarget('README.md', 'docs/guide.md')).toBe('docs/guide.md')
    expect(relativeLinkTarget('docs/a/b.md', '../c.md#part')).toBe('docs/c.md')
    expect(relativeLinkTarget('docs/a/b.md', '/top.md?x=1')).toBe('top.md')
    expect(relativeLinkTarget('docs/index.md', 'my%20notes.md')).toBe('docs/my notes.md')
  })

  it('leaves every other link alone', () => {
    for (const href of [
      '',
      '#heading',
      'https://example.com/a.md',
      'mailto:a@b.c',
      '//cdn.example.com/x',
      '?q=1',
      '../../out.md',
      '%E0%A4%A.md',
    ]) {
      expect(relativeLinkTarget('docs/index.md', href)).toBeNull()
    }
    expect(relativeLinkTarget('README.md', '.')).toBeNull()
    expect(relativeLinkTarget('docs/index.md', '.')).toBe('docs')
  })
})
