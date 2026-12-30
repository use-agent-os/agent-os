import { ChevronDown, TriangleAlert } from 'lucide-react'
import {
  memo,
  useEffect,
  useId,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
} from 'react'
import { formatNumber, t as tShared, tPlural } from '@/i18n'
import '@/i18n/en/webGithub'
import { errorCode, readErrorText } from '@/lib/github/logic'
import { Shown, spelled } from '@/lib/github/marks'
import { parsePatch, type PatchLine } from '@/lib/github/patch'
import {
  changedLines,
  complete,
  FILE_LETTERS,
  fileStatusText,
  startsOpen,
} from '@/lib/github/review-logic'
import { usePatch } from '@/lib/github/use-review'
import { flagText } from '@/lib/github/words'
import type { WorkChange, WorkChangeFile } from '@/lib/protocol/work_change.generated'
import { t } from '~/i18n'
import { Banner, LinkButton, Wait } from '~/views/workspace/parts'
import { useGoOn } from './use-hand-over'

// The files of a change and their lines. Beside each other while the column has room, the
// list above the lines while it has not. The list is one tab stop with the arrow keys
// inside; every file opens and closes in place. What a file holds is never more than text.

/** Lines of the file at this path were in view. */
type OnSeen = (path: string) => void

/** What the list and a file's own row say. *flags*: also what to look at twice, in words. */
function FileName({ file, flags = false }: { file: WorkChangeFile; flags?: boolean }) {
  const { added, removed } = file
  const about = tShared('webGithub.fileAbout', {
    status: fileStatusText(file.status),
    added,
    removed,
  })
  return (
    <>
      <span className="ghr-letter" data-status={file.status} aria-hidden>
        {FILE_LETTERS[file.status]}
      </span>
      <span className="ghr-path">
        <bdi>
          <Shown name>{file.path}</Shown>
        </bdi>
        <span className="sr-only">
          , {[about, ...(flags ? file.flags.map(flagText) : [])].join('. ')}
        </span>
      </span>
      {file.flags.length ? (
        <TriangleAlert size={13} strokeWidth={1.75} className="ghr-flagged" aria-hidden />
      ) : null}
      <span className="ghr-counts" aria-hidden>
        {added ? <span data-kind="add">+{formatNumber(added)}</span> : null}
        {removed ? <span data-kind="del">−{formatNumber(removed)}</span> : null}
      </span>
    </>
  )
}

function Line({ line }: { line: PatchLine }) {
  const { kind } = line
  if (kind === 'part' || kind === 'about') {
    return (
      <div className="ghr-line" data-kind={kind}>
        <span className="ghr-text">
          <Shown>{line.text}</Shown>
        </span>
      </div>
    )
  }
  return (
    <div className="ghr-line" data-kind={kind}>
      <span className="ghr-no" data-side="old" aria-hidden>
        {line.old}
      </span>
      <span className="ghr-no" data-side="new" aria-hidden>
        {line.new}
      </span>
      <span className="ghr-sign" aria-hidden>
        {kind === 'add' ? '+' : kind === 'del' ? '−' : ''}
      </span>
      <span className="ghr-text">
        {kind === 'same' ? null : (
          <span className="sr-only">
            {kind === 'add'
              ? tShared('webGithub.lineAdded', { number: line.new! })
              : tShared('webGithub.lineRemoved', { number: line.old! })}{' '}
          </span>
        )}
        <Shown>{line.text}</Shown>
      </span>
    </div>
  )
}

/**
 * A file can have a hundred thousand lines: not drawn again for the clock, or for a
 * letter typed elsewhere. *onSeen*: some of them were in view.
 */
const Lines = memo(function Lines({
  text,
  file,
  onSeen,
}: {
  text: string
  file: WorkChangeFile
  onSeen: OnSeen
}) {
  const root = useRef<HTMLDivElement>(null)
  const { path } = file
  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return
    const watch = new IntersectionObserver((entries) => {
      if (!entries.some((entry) => entry.isIntersecting)) return
      watch.disconnect()
      onSeen(path)
    })
    watch.observe(root.current!)
    return () => watch.disconnect()
  }, [path, onSeen])
  const lines = parsePatch(text)
  const highest = lines.reduce((most, line) => Math.max(most, line.old ?? 0, line.new ?? 0), 0)
  return (
    <div
      ref={root}
      role="group"
      aria-label={tShared('webGithub.linesOf', { path: spelled(path) })}
      className="ghr-lines"
      style={{ '--ghr-digits': String(highest).length } as CSSProperties}
    >
      {!complete(file, lines) ? (
        <p role="alert" className="ghr-warning ghr-pad">
          <TriangleAlert size={14} strokeWidth={1.75} aria-hidden />
          <span>
            {tShared('webGithub.fileDiffers', { added: file.added, removed: file.removed })}
          </span>
        </p>
      ) : highest ? null : (
        <p className="ghv-note ghr-pad">{tShared('webGithub.fileNoLines')}</p>
      )}
      {lines.map((line, i) => (
        <Line key={i} line={line} />
      ))}
    </div>
  )
})

interface FileProps {
  change: WorkChange
  file: WorkChangeFile
  onSeen: OnSeen
}

function Patch({ change, file, onSeen }: FileProps) {
  const query = usePatch(change, file, true)
  const box = useRef<HTMLDivElement>(null)
  useGoOn(query.isError, () => box.current?.closest('.ghr-file')?.querySelector('button'))
  return <div ref={box}>{linesOf(query, file, onSeen)}</div>
}

/** The lines of *file*, or why they are not there. */
function linesOf(query: ReturnType<typeof usePatch>, file: WorkChangeFile, onSeen: OnSeen) {
  if (query.data !== undefined) return <Lines text={query.data} file={file} onSeen={onSeen} />
  if (!query.isError) {
    return (
      <div className="ghr-pad">
        <Wait label={tShared('webGithub.linesLoading')} />
      </div>
    )
  }
  const gone = errorCode(query.error) === 'UNAVAILABLE'
  return (
    <Banner
      tone="danger"
      text={`${tShared('webGithub.linesError')}.`}
      rest={gone ? tShared('webGithub.linesUnavailable') : spelled(readErrorText(query.error))}
      action={{
        label: t('github.tryAgain'),
        onClick: () => (query.isFetching ? undefined : void query.refetch()),
      }}
    />
  )
}

function File({
  open,
  onToggle,
  ...props
}: FileProps & {
  open: boolean
  onToggle: () => void
}) {
  const { file } = props
  const id = useId()
  return (
    <li className="ghr-file" data-open={open || undefined}>
      <h3 className="ghr-file__head">
        <button
          type="button"
          aria-expanded={open}
          aria-controls={open ? id : undefined}
          onClick={onToggle}
          className="ghr-name"
        >
          <ChevronDown size={14} strokeWidth={1.75} aria-hidden className="ghr-chevron" />
          <FileName file={file} />
        </button>
      </h3>
      {file.oldPath || file.flags.length || !startsOpen(file) ? (
        <ul role="list" className="ghr-file__notes">
          {file.oldPath ? (
            <li>
              <bdi>{tShared('webGithub.fileFrom', { path: spelled(file.oldPath) })}</bdi>
            </li>
          ) : null}
          {file.flags.map((flag) => (
            <li key={flag} data-flag={flag}>
              <TriangleAlert size={13} strokeWidth={1.75} aria-hidden />
              {flagText(flag)}
            </li>
          ))}
          {startsOpen(file) ? null : (
            <li>{tShared('webGithub.fileLong', { count: changedLines(file) })}</li>
          )}
        </ul>
      ) : null}
      {open ? (
        <div id={id}>
          <Patch {...props} />
        </div>
      ) : null}
    </li>
  )
}

/** Up and Down move between files, Home and End to the ends. */
function onListKeyDown(event: KeyboardEvent<HTMLUListElement>) {
  const rows = [...event.currentTarget.querySelectorAll<HTMLElement>('button')]
  const at = rows.indexOf(document.activeElement as HTMLElement)
  const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: rows.length - 1 }[event.key]
  if (at < 0 || to === undefined) return
  event.preventDefault()
  rows[to]?.focus()
}

export function Files({
  change,
  onSeen,
  onSkip,
}: {
  change: WorkChange
  onSeen: OnSeen
  /** Past the files, for a keyboard that would go through all of them. */
  onSkip: () => void
}) {
  const { files } = change
  const [turned, setTurned] = useState<ReadonlySet<string>>(new Set())
  const [current, setCurrent] = useState(files[0]?.path)
  const root = useRef<HTMLUListElement>(null)
  const id = useId()
  const isOpen = (file: WorkChangeFile) => startsOpen(file) !== turned.has(file.path)
  const turn = (path: string) =>
    setTurned((before) => {
      const next = new Set(before)
      if (!next.delete(path)) next.add(path)
      return next
    })
  const go = (file: WorkChangeFile, at: number) => {
    setCurrent(file.path)
    if (!isOpen(file)) turn(file.path)
    // Its name stays in view while its lines are read, so where the file starts is the file's.
    const target = root.current?.children[at]
    target?.querySelector('button')?.focus({ preventScroll: true })
    target?.scrollIntoView?.({ block: 'start' })
  }
  const many = files.length > 1
  return (
    <section aria-labelledby={id} data-area="files" className="ghr-section">
      <header className="ghr-section__head">
        <h2 id={id} tabIndex={-1} className="ghv-heading">
          {tShared('webGithub.filesTitle')}
        </h2>
        <p className="ghv-note">
          {tPlural('webGithub.filesSum', files.length, {
            added: change.linesAdded,
            removed: change.linesRemoved,
          })}
        </p>
        {many ? <LinkButton onClick={onSkip}>{tShared('webGithub.filesSkip')}</LinkButton> : null}
      </header>
      <div className="ghr-split" data-many={many || undefined}>
        {many ? (
          <ul
            role="list"
            aria-label={tShared('webGithub.filesList')}
            onKeyDown={onListKeyDown}
            className="ghr-list"
          >
            {files.map((file, at) => (
              <li key={file.path}>
                <button
                  type="button"
                  tabIndex={file.path === current ? undefined : -1}
                  onFocus={() => setCurrent(file.path)}
                  onClick={() => go(file, at)}
                  className="ghr-name"
                >
                  <FileName file={file} flags />
                </button>
              </li>
            ))}
          </ul>
        ) : null}
        <ul role="list" ref={root} className="ghr-files">
          {files.map((file) => (
            <File
              key={file.path}
              change={change}
              file={file}
              open={isOpen(file)}
              onSeen={onSeen}

              onToggle={() => {
                setCurrent(file.path)
                turn(file.path)
              }}
            />
          ))}
        </ul>
      </div>
    </section>
  )
}
