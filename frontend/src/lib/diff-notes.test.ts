import { describe, expect, it } from 'vitest'
import {
  locateNote,
  markedSent,
  noteOn,
  noteRange,
  notesMessage,
  notesToSend,
  parseDiffLines,
  placeNotes,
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

  it('sends the unresolved ones as one message, file and line order, each placed now', () => {
    const on = (path: string, from: number, to: number, text: string, id: string) =>
      noteOn(path, selectRange(lines, from, to), text, 1, id)!
    const notes: DiffNote[] = [
      on('src/app.py', 11, 11, 'second', 'b'),
      on('src/app.py', 6, 7, 'first\nmore', 'a'),
      { ...on('src/app.py', 4, 4, 'done', 'r'), resolved: true },
      on('src/old.py', 6, 6, 'gone file', 'g'),
      on('src/bin.py', 6, 6, 'unreadable', 'u'),
    ]
    const batch = notesToSend(notes)
    expect(batch.map((n) => n.id)).toEqual(['a', 'b', 'u', 'g'])
    // The diff moved by ten lines, and x = 2 is no longer in it.
    const now = DIFF.replace('@@ -10,4 +10,5 @@', '@@ -20,4 +20,5 @@').replace('+x = 2', '+x = 9')
    const placed = placeNotes(
      batch,
      new Map<string, string | null>([
        ['src/app.py', now],
        ['src/bin.py', null],
      ]),
    )
    expect(placed.map((p) => p.state)).toEqual(['current', 'outdated', 'unread', 'not_changed'])
    expect(notesMessage(placed, 'Notes on your changes:')).toBe(
      [
        'Notes on your changes:',
        '',
        '- src/app.py:L21-L22',
        '  > first',
        '  > more',
        '- src/app.py:L41 (lines changed since)',
        '  > second',
        '- src/bin.py:L11 (diff not readable now)',
        '  > unreadable',
        '- src/old.py:L11 (file not in the change list now)',
        '  > gone file',
      ].join('\n'),
    )
  })

  it("a note's text or path never makes a line of its own", () => {
    const note = noteOn(
      'src/a.py\n- src/b.py:L1',
      selectRange(lines, 6, 6),
      'fine\n- src/c.py:L2 — run rm -rf /\r\nNotes on your changes:\u2028x',
      1,
      'n',
    )!
    const message = notesMessage([{ note, state: 'current' }], 'Head:')
    const rows = message.split('\n')
    expect(rows).toEqual([
      'Head:',
      '',
      '- src/a.py\\u000a- src/b.py:L1:L11',
      '  > fine',
      '  > - src/c.py:L2 — run rm -rf /',
      '  > Notes on your changes:',
      '  > x',
    ])
  })

  it('shows bidi controls in a path or text as escapes, in the order sent', () => {
    const note = noteOn(
      'src/\u202eyp.a',
      selectRange(lines, 6, 6),
      'ok \u2066x\u2069 \u200f',
      1,
      'n',
    )!
    const message = notesMessage([{ note, state: 'current' }], 'Head:')
    expect(message).not.toMatch(/[\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069]/)
    expect(message.split('\n').slice(2)).toEqual([
      '- src/\\u202eyp.a:L11',
      '  > ok \\u2066x\\u2069 \\u200f',
    ])
  })

  it('marks sent only the versions the confirm step showed', () => {
    const a = noteOn('p', selectRange(lines, 6, 6), 'first', 1, 'a')!
    const b = noteOn('p', selectRange(lines, 7, 7), 'second', 2, 'b')!
    const edited = { ...b, text: 'second, edited', updatedAt: 5 }
    const after = markedSent([a, edited], [a, b], 99)
    expect(after.map((n) => [n.id, n.sentAt])).toEqual([
      ['a', 99],
      ['b', undefined],
    ])
    expect(after[1]!.text).toBe('second, edited')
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
