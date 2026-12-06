import { describe, expect, it } from 'vitest'
import {
  locateNote,
  noteOn,
  noteRange,
  notesMessage,
  notesToSend,
  parseDiffLines,
  parseNotes,
  selectRange,
  type DiffNote,
} from './diff-notes'

const DIFF = [
  'diff --git a/src/app.py b/src/app.py',
  '--- a/src/app.py',
  '+++ b/src/app.py',
  '@@ -10,4 +10,5 @@ def main():',
  ' a = 1',
  '-b = 2',
  '+b = 3',
  '+c = 4',
  ' return a',
  '@@ -40,2 +41,2 @@',
  '-x = 1',
  '+x = 2',
  '',
].join('\n')

describe('parseDiffLines', () => {
  it('numbers each line in the old and the new file', () => {
    const lines = parseDiffLines(DIFF)
    expect(lines.slice(0, 4).map((l) => l.kind)).toEqual(['meta', 'meta', 'meta', 'hunk'])
    const rows = lines.slice(4, 9).map((l) => [l.kind, l.oldNo, l.newNo])
    expect(rows).toEqual([
      ['ctx', 10, 10],
      ['del', 11, null],
      ['add', null, 11],
      ['add', null, 12],
      ['ctx', 12, 13],
    ])
    expect(lines[10]).toMatchObject({ kind: 'del', oldNo: 40, hunk: '@@ -40,2 +41,2 @@' })
    expect(lines[11]).toMatchObject({ kind: 'add', newNo: 41 })
  })
})

describe('notes', () => {
  const lines = parseDiffLines(DIFF)

  it('a range stays in its hunk and names new-file lines', () => {
    expect(selectRange(lines, 6, 11).map((l) => l.index)).toEqual([6, 7, 8])
    expect(selectRange(lines, 3, 6)).toEqual([])
    const note = noteOn('src/app.py', selectRange(lines, 5, 7), 'why 3?', 7, 'n1')!
    expect(note).toMatchObject({
      side: 'new',
      start: 11,
      end: 12,
      anchor: { lines: ['-b = 2', '+b = 3', '+c = 4'], hunk: '@@ -10,4 +10,5 @@ def main():' },
    })
    expect(noteRange(note)).toBe('src/app.py:L11-L12')
    const removed = noteOn('src/app.py', selectRange(lines, 5, 5), 'gone', 7, 'n2')!
    expect(noteRange(removed)).toBe('src/app.py:L11 (removed lines)')
    expect(noteOn('src/app.py', selectRange(lines, 5, 5), '   ', 7)).toBeNull()
  })

  it('follows its lines when the diff moves, and is outdated when they are gone', () => {
    const note = noteOn('src/app.py', selectRange(lines, 6, 7), 'n', 1, 'n1')!
    const moved = parseDiffLines(
      DIFF.replace('@@ -10,4 +10,5 @@ def main():', '@@ -20,4 +20,5 @@ def main():'),
    )
    expect(locateNote(note, moved)).toMatchObject({ from: 6, to: 7, start: 21, end: 22 })
    const changed = parseDiffLines(DIFF.replace('+c = 4', '+c = 5'))
    expect(locateNote(note, changed)).toBeNull()
  })

  it('of two places with the same lines, picks its own hunk', () => {
    const twice = parseDiffLines(DIFF.replace('-x = 1\n+x = 2', '-b = 2\n+b = 3'))
    const second = noteOn('src/app.py', selectRange(twice, 11, 11), 'n', 1, 'n2')!
    expect(locateNote(second, twice)).toMatchObject({ from: 11, start: 41 })
  })

  it('sends the unresolved ones as one message, file and line order', () => {
    const base = { side: 'new' as const, anchor: { lines: ['+x'] }, createdAt: 1 }
    const notes: DiffNote[] = [
      { ...base, id: 'b', path: 'src/b.py', start: 4, end: 4, text: 'second', resolved: false },
      {
        ...base,
        id: 'a',
        path: 'src/a.py',
        start: 10,
        end: 12,
        text: 'first\nmore',
        resolved: false,
      },
      { ...base, id: 'r', path: 'src/a.py', start: 1, end: 1, text: 'done', resolved: true },
    ]
    const batch = notesToSend(notes)
    expect(batch.map((n) => n.id)).toEqual(['a', 'b'])
    expect(notesMessage(batch, 'Notes on your changes:', new Set(['b']))).toBe(
      [
        'Notes on your changes:',
        '',
        '- src/a.py:L10-L12 — first',
        '  more',
        '- src/b.py:L4 (lines changed since) — second',
      ].join('\n'),
    )
  })

  it('reads stored notes, dropping malformed ones', () => {
    expect(
      parseNotes([
        { id: 'n', path: 'p', start: 1, end: 2, text: 't', anchor: { lines: ['+a'] }, sentAt: 9 },
        { id: 'x', path: 'p', start: 1, end: 2, text: 't', anchor: { lines: [] } },
        'junk',
      ]),
    ).toEqual([
      {
        id: 'n',
        path: 'p',
        side: 'new',
        start: 1,
        end: 2,
        text: 't',
        anchor: { lines: ['+a'] },
        resolved: false,
        createdAt: 0,
        sentAt: 9,
      },
    ])
  })
})
