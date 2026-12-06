import { useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import { getLocale, t, tPlural } from '@/i18n'
import '@/i18n/en/webActivity'
import {
  locateNote,
  MAX_NOTE_TEXT,
  MAX_NOTES,
  noteOn,
  noteRange,
  notesMessage,
  notesToSend,
  notable,
  parseDiffLines,
  rangeOf,
  selectRange,
  type DiffLine,
  type DiffNote,
  type LocatedNote,
} from '@/lib/diff-notes'
import type { DiffNotes } from '@/lib/use-diff-notes'
import { highlightSource } from '@/lib/code-highlight'
import { plain } from '@/lib/session-panel/text'
import { HIGHLIGHT_MAX_CHARS } from '@/lib/workspace-files'
import './noted-diff.css'

/** Lines per block: blocks off screen are skipped by layout (`content-visibility`). */
const BLOCK_LINES = 200

/**
 * Each line's highlighted HTML (escaped text in highlight.js's class-only
 * spans; `highlightSource` sanitizes). Highlighted a block at a time and cut
 * at line feeds: the diff grammar colours line by line, so a span never
 * crosses one; a block whose cut does not add up stays plain.
 */
export function highlightLines(lines: readonly DiffLine[]): string[] {
  const total = lines.reduce((n, l) => n + l.text.length + 1, 0)
  const language = total > HIGHLIGHT_MAX_CHARS ? undefined : 'diff'
  const out: string[] = []
  for (let at = 0; at < lines.length; at += BLOCK_LINES) {
    const block = lines.slice(at, at + BLOCK_LINES).map((l) => l.text)
    const parts = highlightSource(block.join('\n'), language).split('\n')
    const balanced =
      parts.length === block.length &&
      parts.every((part) => part.split('<span').length === part.split('</span>').length)
    out.push(...(balanced ? parts : block.map((line) => highlightSource(line, undefined))))
  }
  return out
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error ?? '')
}

function timeOf(at: number): string {
  return new Intl.DateTimeFormat(getLocale(), { hour: '2-digit', minute: '2-digit' }).format(
    new Date(at),
  )
}

function rangeWords(start: number, end: number): string {
  return start === end
    ? t('webActivity.noteLine', { line: start })
    : t('webActivity.noteLines', { start, end })
}

function NoteComposer({
  range,
  initial = '',
  onSave,
  onCancel,
}: {
  range: string
  initial?: string
  onSave(text: string): Promise<void>
  onCancel(): void
}) {
  const [text, setText] = useState(initial)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const field = useRef<HTMLTextAreaElement>(null)
  useEffect(() => field.current?.focus(), [])
  const save = async () => {
    if (!text.trim() || busy) return
    setBusy(true)
    setError(null)
    try {
      await onSave(text)
    } catch (e) {
      setError(t('webActivity.notesSaveFailed', { message: errorText(e) }))
      setBusy(false)
    }
  }
  return (
    <div className="nd-composer" data-testid="note-composer">
      <textarea
        ref={field}
        value={text}
        maxLength={MAX_NOTE_TEXT}
        rows={3}
        aria-label={t('webActivity.notePlaceholder', { range })}
        placeholder={t('webActivity.notePlaceholder', { range })}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
            e.preventDefault()
            void save()
          } else if (e.key === 'Escape') {
            e.preventDefault()
            onCancel()
          }
        }}
      />
      {error ? (
        <p role="alert" className="nd-error">
          {error}
        </p>
      ) : null}
      <div className="nd-actions">
        <button type="button" className="nd-button" onClick={onCancel}>
          {t('webActivity.noteCancel')}
        </button>
        <button
          type="button"
          className="nd-button nd-button--primary"
          disabled={!text.trim() || busy}
          onClick={() => void save()}
        >
          {t('webActivity.noteSave')}
        </button>
      </div>
    </div>
  )
}

function NoteCard({
  note,
  located,
  notes,
}: {
  note: DiffNote
  located: LocatedNote | null
  notes: DiffNotes
}) {
  const [editing, setEditing] = useState(false)
  const range = located ? rangeWords(located.start, located.end) : rangeWords(note.start, note.end)
  const change = (patch: (n: DiffNote) => DiffNote | null) =>
    notes
      .update((all) =>
        all.flatMap((n) => {
          if (n.id !== note.id) return [n]
          const next = patch(n)
          return next ? [next] : []
        }),
      )
      .catch(() => undefined)
  if (editing) {
    return (
      <NoteComposer
        range={range}
        initial={note.text}
        onCancel={() => setEditing(false)}
        onSave={async (text) => {
          await notes.update((all) =>
            all.map((n) => (n.id === note.id ? { ...n, text, updatedAt: Date.now() } : n)),
          )
          setEditing(false)
        }}
      />
    )
  }
  return (
    <article
      className="nd-note"
      data-resolved={note.resolved || undefined}
      data-outdated={located ? undefined : true}
      aria-label={`${noteRange(note)}: ${note.text}`}
    >
      <header className="nd-note-head">
        <span className="nd-note-range">{range}</span>
        {located ? null : (
          <span className="nd-chip nd-chip--outdated" title={t('webActivity.noteOutdatedHint')}>
            {t('webActivity.noteOutdated')}
          </span>
        )}
        {note.resolved ? <span className="nd-chip">{t('webActivity.noteResolved')}</span> : null}
        {note.sentAt ? (
          <span className="nd-chip nd-chip--sent">
            {t('webActivity.noteSent', { time: timeOf(note.sentAt) })}
          </span>
        ) : null}
        <span className="nd-note-tools">
          <button
            type="button"
            className="nd-link"
            onClick={() => void change((n) => ({ ...n, resolved: !n.resolved }))}
          >
            {note.resolved ? t('webActivity.noteReopen') : t('webActivity.noteResolve')}
          </button>
          <button type="button" className="nd-link" onClick={() => setEditing(true)}>
            {t('webActivity.noteEdit')}
          </button>
          <button type="button" className="nd-link" onClick={() => void change(() => null)}>
            {t('webActivity.noteDelete')}
          </button>
        </span>
      </header>
      <p className="nd-note-text">{note.text}</p>
    </article>
  )
}

/**
 * A file's unified diff with line numbers that take notes: click a number to
 * note that line, Shift-click another in the same hunk to note the range.
 * Notes show under their last line, follow their lines when the diff changes,
 * and are listed as outdated when their lines are gone. Shared by the web
 * console's and the desktop app's Changes view.
 */
export function NotedDiff({
  path,
  text,
  notes,
  label,
  onLocate,
}: {
  /** The file's path as the change list shows it: what a note names. */
  path: string
  text: string
  notes: DiffNotes
  label: string
  /** Where this file's notes are now (null: outdated), for the send. */
  onLocate?(path: string, located: ReadonlyMap<string, LocatedNote | null>): void
}) {
  const lines = useMemo(() => parseDiffLines(plain(text)), [text])
  const html = useMemo(() => highlightLines(lines), [lines])
  const fileNotes = useMemo(() => notes.notes.filter((n) => n.path === path), [notes.notes, path])
  const located = useMemo(() => {
    const map = new Map<string, LocatedNote | null>()
    for (const note of fileNotes) map.set(note.id, locateNote(note, lines))
    return map
  }, [fileNotes, lines])
  useEffect(() => onLocate?.(path, located), [onLocate, path, located])

  const [selection, setSelection] = useState<{ anchor: number; focus: number } | null>(null)
  const selected = useMemo(
    () => (selection ? selectRange(lines, selection.anchor, selection.focus) : []),
    [lines, selection],
  )
  const selectedSet = useMemo(() => new Set(selected.map((l) => l.index)), [selected])
  const composerAt = selected.length > 0 ? selected[selected.length - 1]!.index : -1

  const notesAt = useMemo(() => {
    const map = new Map<number, DiffNote[]>()
    for (const note of fileNotes) {
      const at = located.get(note.id)
      if (!at) continue
      map.set(at.to, [...(map.get(at.to) ?? []), note])
    }
    return map
  }, [fileNotes, located])
  const noted = useMemo(() => {
    const set = new Set<number>()
    for (const at of located.values()) if (at) for (let i = at.from; i <= at.to; i++) set.add(i)
    return set
  }, [located])
  const outdated = fileNotes.filter((n) => !located.get(n.id))
  const editable = !notes.unsupported && notes.loaded && notes.notes.length < MAX_NOTES

  const pick = (e: MouseEvent, line: DiffLine) => {
    if (!editable) return
    if (e.shiftKey && selection && lines[selection.anchor]?.hunk === line.hunk) {
      setSelection({ anchor: selection.anchor, focus: line.index })
    } else {
      setSelection({ anchor: line.index, focus: line.index })
    }
  }

  const row = (line: DiffLine): ReactNode => {
    const number = line.newNo ?? line.oldNo
    const extras: ReactNode[] = []
    if (line.index === composerAt) {
      const span = rangeOf(selected)
      const range = rangeWords(span.start, span.end)
      extras.push(
        <NoteComposer
          key="composer"
          range={range}
          onCancel={() => setSelection(null)}
          onSave={async (body) => {
            const note = noteOn(path, selected, body, Date.now())
            if (!note) return
            await notes.update((all) => [...all, note])
            setSelection(null)
          }}
        />,
      )
    }
    for (const note of notesAt.get(line.index) ?? []) {
      extras.push(
        <NoteCard key={note.id} note={note} located={located.get(note.id)!} notes={notes} />,
      )
    }
    return (
      <div key={line.index} className="nd-line-group">
        <div
          className="nd-line"
          data-kind={line.kind}
          data-selected={selectedSet.has(line.index) || undefined}
          data-noted={noted.has(line.index) || undefined}
        >
          {notable(line) && number !== null ? (
            <button
              type="button"
              className="nd-gutter"
              disabled={!editable}
              aria-label={
                noted.has(line.index)
                  ? t('webActivity.noteHasNotes', { line: number })
                  : line.kind === 'del'
                    ? t('webActivity.noteSelectRemoved', { line: number })
                    : t('webActivity.noteSelectLine', { line: number })
              }
              aria-pressed={selectedSet.has(line.index)}
              onClick={(e) => pick(e, line)}
            >
              {line.kind === 'del' ? `-${number}` : number}
            </button>
          ) : (
            <span className="nd-gutter nd-gutter--blank" aria-hidden />
          )}
          <code
            className="nd-code hljs"
            // Escaped text and hljs spans only (highlightSource sanitizes).
            dangerouslySetInnerHTML={{ __html: html[line.index] ?? '' }}
          />
        </div>
        {extras.length > 0 ? <div className="nd-extras">{extras}</div> : null}
      </div>
    )
  }

  const blocks: DiffLine[][] = []
  for (let at = 0; at < lines.length; at += BLOCK_LINES)
    blocks.push(lines.slice(at, at + BLOCK_LINES))

  return (
    <div className="nd-root">
      <div role="region" aria-label={label} tabIndex={0} className="nd-diff">
        {blocks.map((block, i) => {
          const busy = block.some((l) => l.index === composerAt || notesAt.has(l.index))
          return (
            <div
              key={i}
              className="nd-block"
              // A block with a note or the composer is always laid out: its height is not lines alone.
              data-static={busy || undefined}
              style={{ ['--nd-lines' as string]: block.length }}
            >
              {block.map(row)}
            </div>
          )
        })}
      </div>
      {outdated.length > 0 ? (
        <section className="nd-outdated" aria-label={t('webActivity.noteOutdated')}>
          <p className="nd-hint">{t('webActivity.noteOutdatedHint')}</p>
          {outdated.map((note) => (
            <NoteCard key={note.id} note={note} located={null} notes={notes} />
          ))}
        </section>
      ) : null}
      {editable && fileNotes.length === 0 && !selection ? (
        <p className="nd-hint">{t('webActivity.notesEmpty')}</p>
      ) : null}
    </div>
  )
}

/** Sent notes carry when: they stay, and go again with the next batch until resolved. */
async function markSent(notes: DiffNotes, batch: readonly DiffNote[]): Promise<void> {
  const ids = new Set(batch.map((n) => n.id))
  const now = Date.now()
  await notes
    .update((all) => all.map((n) => (ids.has(n.id) ? { ...n, sentAt: now } : n)))
    .catch(() => undefined)
}

/**
 * The view's notes in one line, and "Send notes": every unresolved note goes
 * to the session as one message (`path:Lstart-Lend — note`), through the
 * console's own send. Sent notes are marked sent and stay until resolved, so
 * an unresolved one goes again with the next batch.
 */
export function DiffNotesBar({
  notes,
  located,
  onSend,
  disabled = false,
}: {
  notes: DiffNotes
  /** Where notes are now, per note id, for the files that were opened. */
  located: ReadonlyMap<string, LocatedNote | null>
  onSend(message: string): Promise<void>
  disabled?: boolean
}) {
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null)
  const batch = notesToSend(notes.notes)
  if (notes.notes.length === 0 && !status) return null
  const send = async () => {
    if (busy || batch.length === 0) return
    setBusy(true)
    setStatus(null)
    const outdated = new Set<string>()
    const current = batch.map((note) => {
      const at = located.get(note.id)
      if (at === null) outdated.add(note.id)
      return at ? { ...note, side: at.side, start: at.start, end: at.end } : note
    })
    try {
      await onSend(notesMessage(current, t('webActivity.notesMessageHead'), outdated))
      await markSent(notes, batch)
      setStatus({ ok: true, text: tPlural('webActivity.notesSent', batch.length) })
    } catch (e) {
      setStatus({ ok: false, text: t('webActivity.notesSendFailed', { message: errorText(e) }) })
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="nd-bar" role="group" aria-label={t('webActivity.notesTitle')}>
      <span className="nd-bar-count">{tPlural('webActivity.notesCount', notes.notes.length)}</span>
      {status ? (
        <span role="status" className={status.ok ? 'nd-bar-status' : 'nd-error'}>
          {status.text}
        </span>
      ) : null}
      <button
        type="button"
        className="nd-button nd-button--primary"
        title={t('webActivity.notesSendHint')}
        disabled={disabled || busy || batch.length === 0}
        onClick={() => void send()}
      >
        {batch.length > 0
          ? tPlural('webActivity.notesSendCount', batch.length)
          : t('webActivity.notesSend')}
      </button>
    </div>
  )
}
