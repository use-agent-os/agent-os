/**
 * Line notes on a session's changes: the operator notes a line or a range of a
 * file's diff, and sends the unresolved notes to the session as one message.
 * Shared by both consoles (views/diff-notes/NotedDiff.tsx); stored by the
 * gateway per session (`sessions.diff_notes.get` / `.set`).
 *
 * A note is anchored by its file, the noted lines' text (with their `+`, `-`
 * or space) and its hunk's header, not by line numbers alone: when the diff
 * changes, the note follows its lines, and when they are gone it is outdated.
 */

export type DiffLineKind = 'meta' | 'hunk' | 'add' | 'del' | 'ctx'

export interface DiffLine {
  /** Position in the diff's lines. */
  index: number
  kind: DiffLineKind
  /** The line as the diff has it, prefix included. */
  text: string
  /** Line number in the old file (removed and context lines). */
  oldNo: number | null
  /** Line number in the new file (added and context lines). */
  newNo: number | null
  /** The header of the hunk the line is in. */
  hunk: string | null
}

export type NoteSide = 'new' | 'old'

export interface DiffNote {
  id: string
  path: string
  /** `new`: line numbers of the changed file; `old`: a range of removed lines only. */
  side: NoteSide
  start: number
  end: number
  text: string
  anchor: { lines: string[]; hunk?: string }
  resolved: boolean
  createdAt: number
  updatedAt?: number
  sentAt?: number
}

/** The gateway keeps at most this many notes per session, and this much text per note. */
export const MAX_NOTES = 200
export const MAX_NOTE_TEXT = 4000
const MAX_ANCHOR_LINES = 50
const MAX_ANCHOR_LINE_CHARS = 1000

const HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/

/** The diff's lines with their numbers in the old and the new file. */
export function parseDiffLines(text: string): DiffLine[] {
  const source = text.replace(/\r\n?/g, '\n')
  if (!source) return []
  const raw = (source.endsWith('\n') ? source.slice(0, -1) : source).split('\n')
  const lines: DiffLine[] = []
  let oldNo = 0
  let newNo = 0
  let hunk: string | null = null
  for (const [index, line] of raw.entries()) {
    const head = HUNK.exec(line)
    if (head) {
      oldNo = Number(head[1])
      newNo = Number(head[2])
      hunk = line
      lines.push({ index, kind: 'hunk', text: line, oldNo: null, newNo: null, hunk })
      continue
    }
    if (hunk === null || line.startsWith('\\')) {
      lines.push({ index, kind: 'meta', text: line, oldNo: null, newNo: null, hunk })
      continue
    }
    if (line.startsWith('+')) {
      lines.push({ index, kind: 'add', text: line, oldNo: null, newNo: newNo++, hunk })
    } else if (line.startsWith('-')) {
      lines.push({ index, kind: 'del', text: line, oldNo: oldNo++, newNo: null, hunk })
    } else {
      lines.push({ index, kind: 'ctx', text: line, oldNo: oldNo++, newNo: newNo++, hunk })
    }
  }
  return lines
}

/** Whether a line can carry a note (a changed or context line of a hunk). */
export function notable(line: DiffLine | undefined): line is DiffLine {
  return !!line && (line.kind === 'add' || line.kind === 'del' || line.kind === 'ctx')
}

/** The line numbers a run of diff lines covers, on the side a note uses. */
export function rangeOf(lines: readonly DiffLine[]): {
  side: NoteSide
  start: number
  end: number
} {
  const news = lines.map((l) => l.newNo).filter((n): n is number => n !== null)
  if (news.length > 0) return { side: 'new', start: Math.min(...news), end: Math.max(...news) }
  const olds = lines.map((l) => l.oldNo).filter((n): n is number => n !== null)
  return { side: 'old', start: Math.min(...olds), end: Math.max(...olds) }
}

/**
 * The notable lines between two clicked lines (either order), within the first
 * one's hunk: a range never spans hunks.
 */
export function selectRange(lines: readonly DiffLine[], from: number, to: number): DiffLine[] {
  const first = lines[from]
  if (!notable(first)) return []
  const [lo, hi] = from <= to ? [from, to] : [to, from]
  return lines.slice(lo, hi + 1).filter((l) => notable(l) && l.hunk === first.hunk)
}

export function newNoteId(): string {
  const bytes = new Uint8Array(8)
  globalThis.crypto.getRandomValues(bytes)
  return 'n' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}

/** A note on *selected* (from {@link selectRange}), anchored by their text and hunk. */
export function noteOn(
  path: string,
  selected: readonly DiffLine[],
  text: string,
  now: number,
  id: string = newNoteId(),
): DiffNote | null {
  if (selected.length === 0 || !text.trim()) return null
  const anchorLines = selected
    .slice(0, MAX_ANCHOR_LINES)
    .map((l) => l.text.slice(0, MAX_ANCHOR_LINE_CHARS))
  const hunk = selected[0]!.hunk
  return {
    id,
    path,
    ...rangeOf(selected),
    text: text.slice(0, MAX_NOTE_TEXT),
    anchor: hunk
      ? { lines: anchorLines, hunk: hunk.slice(0, MAX_ANCHOR_LINE_CHARS) }
      : { lines: anchorLines },
    resolved: false,
    createdAt: now,
  }
}

export interface LocatedNote {
  /** First and last diff line the note is on now. */
  from: number
  to: number
  side: NoteSide
  start: number
  end: number
}

/**
 * Where a note's lines are in this diff, or null when they are not
 * (outdated). Its lines must follow each other unchanged; of several matches,
 * the one in the same hunk, then the one nearest its old line numbers, wins.
 */
export function locateNote(note: DiffNote, lines: readonly DiffLine[]): LocatedNote | null {
  const want = note.anchor.lines
  if (want.length === 0) return null
  const rows = lines.filter(notable)
  let best: { at: number; score: number } | null = null
  for (let at = 0; at + want.length <= rows.length; at++) {
    let match = true
    for (let k = 0; k < want.length; k++) {
      if (rows[at + k]!.text.slice(0, MAX_ANCHOR_LINE_CHARS) !== want[k]) {
        match = false
        break
      }
    }
    if (!match) continue
    const run = rows.slice(at, at + want.length)
    // A match split by a hunk header is not the noted run.
    if (run.some((l) => l.hunk !== run[0]!.hunk)) continue
    const range = rangeOf(run)
    const sameHunk = note.anchor.hunk !== undefined && run[0]!.hunk === note.anchor.hunk ? 0 : 1
    const score = sameHunk * 1e9 + Math.abs(range.start - note.start)
    if (!best || score < best.score) best = { at, score }
  }
  if (!best) return null
  const run = rows.slice(best.at, best.at + want.length)
  return { from: run[0]!.index, to: run[run.length - 1]!.index, ...rangeOf(run) }
}

const escaped = (c: string) => `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`

/** Bidi controls, which can show text in another order than it is sent in. */
const BIDI = /[\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069]/g

/** Bidi controls as `\uXXXX`: the text reads in the order it is sent in. */
export function noBidi(value: string): string {
  return value.replace(BIDI, escaped)
}

/**
 * Control characters, line breaks and bidi controls as `\uXXXX`: a path or a
 * hunk stays on its own line, in the order it is sent in.
 */
export function oneLine(value: string): string {
  return noBidi(value).replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g, escaped)
}

/** `path:L10` or `path:L10-L12`; a removed range says so. */
export function noteRange(note: Pick<DiffNote, 'path' | 'side' | 'start' | 'end'>): string {
  const lines = note.start === note.end ? `L${note.start}` : `L${note.start}-L${note.end}`
  return `${oneLine(note.path)}:${lines}${note.side === 'old' ? ' (removed lines)' : ''}`
}

/** The notes a send carries: every unresolved one, in file then line order. */
export function notesToSend(notes: readonly DiffNote[]): DiffNote[] {
  return notes
    .filter((n) => !n.resolved)
    .sort((a, b) => a.path.localeCompare(b.path) || a.start - b.start || a.createdAt - b.createdAt)
}

/**
 * Where a note stands against the diff now: on its lines (`current`), its
 * lines gone (`outdated`), its file not in the change list now
 * (`not_changed`), or its file's diff not readable now (`unread`).
 */
export type NoteState = 'current' | 'outdated' | 'not_changed' | 'unread'

export interface PlacedNote {
  /** The note, with the line numbers its lines have now when `current`. */
  note: DiffNote
  state: NoteState
}

/**
 * Every note of a send placed against the diffs as they are now. *diffs* holds
 * each changed file's diff text by the path a note names (null: not
 * readable); a path it lacks is not among the changes.
 */
export function placeNotes(
  batch: readonly DiffNote[],
  diffs: ReadonlyMap<string, string | null>,
): PlacedNote[] {
  const parsed = new Map<string, DiffLine[]>()
  return batch.map((note) => {
    if (!diffs.has(note.path)) return { note, state: 'not_changed' }
    const text = diffs.get(note.path)
    if (text === null || text === undefined) return { note, state: 'unread' }
    let lines = parsed.get(note.path)
    if (!lines) {
      lines = parseDiffLines(text)
      parsed.set(note.path, lines)
    }
    const at = locateNote(note, lines)
    return at
      ? { note: { ...note, side: at.side, start: at.start, end: at.end }, state: 'current' }
      : { note, state: 'outdated' }
  })
}

const STATE_SUFFIX: Record<NoteState, string> = {
  current: '',
  outdated: ' (lines changed since)',
  not_changed: ' (file not in the change list now)',
  unread: ' (diff not readable now)',
}

/**
 * The one message a send puts in the session: a head line, then per note its
 * `path:Lstart-Lend` and, under it, the note's text quoted line by line (`> `),
 * so a note's text can never pass for another note or for the head. A note
 * not on its lines now says why.
 */
export function notesMessage(placed: readonly PlacedNote[], head: string): string {
  const items = placed.map(({ note, state }) => {
    const body = note.text
      .trim()
      .split(/\r\n|[\r\n\u2028\u2029]/)
      .map((line) => `  > ${noBidi(line)}`.trimEnd())
    return [`- ${noteRange(note)}${STATE_SUFFIX[state]}`, ...body].join('\n')
  })
  return [head, '', ...items].join('\n')
}

/** Whether *a* is still the version of the note *b* that was reviewed. */
function sameVersion(a: DiffNote, b: DiffNote): boolean {
  return (
    a.id === b.id &&
    a.text === b.text &&
    a.path === b.path &&
    a.side === b.side &&
    a.start === b.start &&
    a.end === b.end &&
    a.updatedAt === b.updatedAt
  )
}

/**
 * *all* with the notes a send carried marked sent at *now*: only a note still
 * as it was reviewed. One edited since (here or on another device) was not
 * sent as it reads now, and stays unsent.
 */
export function markedSent(
  all: readonly DiffNote[],
  reviewed: readonly DiffNote[],
  now: number,
): DiffNote[] {
  const byId = new Map(reviewed.map((n) => [n.id, n]))
  return all.map((n) => {
    const was = byId.get(n.id)
    return was && sameVersion(n, was) ? { ...n, sentAt: now } : n
  })
}

/** Notes as the gateway sent them: malformed entries are dropped. */
export function parseNotes(raw: unknown): DiffNote[] {
  if (!Array.isArray(raw)) return []
  const notes: DiffNote[] = []
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue
    const n = item as Record<string, unknown>
    const anchor = n.anchor as { lines?: unknown; hunk?: unknown } | undefined
    const lines = Array.isArray(anchor?.lines)
      ? anchor.lines.filter((l): l is string => typeof l === 'string')
      : []
    if (
      typeof n.id !== 'string' ||
      typeof n.path !== 'string' ||
      typeof n.text !== 'string' ||
      typeof n.start !== 'number' ||
      typeof n.end !== 'number' ||
      lines.length === 0
    ) {
      continue
    }
    notes.push({
      id: n.id,
      path: n.path,
      side: n.side === 'old' ? 'old' : 'new',
      start: n.start,
      end: n.end,
      text: n.text,
      anchor: typeof anchor?.hunk === 'string' ? { lines, hunk: anchor.hunk } : { lines },
      resolved: n.resolved === true,
      createdAt: typeof n.createdAt === 'number' ? n.createdAt : 0,
      ...(typeof n.updatedAt === 'number' ? { updatedAt: n.updatedAt } : {}),
      ...(typeof n.sentAt === 'number' ? { sentAt: n.sentAt } : {}),
    })
  }
  return notes
}
