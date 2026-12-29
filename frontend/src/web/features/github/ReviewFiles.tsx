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
import { formatNumber, t, tPlural } from '@/i18n'
import '@/i18n/en/webGithub'
import { errorCode, readErrorText } from '@/lib/github/logic'
import { parsePatch, type PatchLine } from '@/lib/github/patch'
import { changedLines, complete, startsOpen } from '@/lib/github/review-logic'
import { usePatch } from '@/lib/github/use-review'
import { flagText } from '@/lib/github/words'
import type { WorkChange, WorkChangeFile } from '@/lib/protocol/work_change.generated'
import { ErrorState, LoadingRegion, Skeleton } from '@/web/components/ui/states'
import { Shown, spelled } from './marks'
import { Section } from './ReviewSection'

// The files of a change and their lines. The list is one tab stop with the arrow
// keys inside; every file under it opens and closes in place. Nothing here needs
// an unlock, and nothing a file holds is ever more than text.

const LETTERS: Record<WorkChangeFile['status'], string> = {
  added: 'A',
  modified: 'M',
  deleted: 'D',
  renamed: 'R',
}

function statusText(status: WorkChangeFile['status']): string {
  switch (status) {
    case 'added':
      return t('webGithub.fileAdded')
    case 'deleted':
      return t('webGithub.fileDeleted')
    case 'renamed':
      return t('webGithub.fileRenamed')
    default:
      return t('webGithub.fileModified')
  }
}

/**
 * The letter, the name and the counts: what the list and a file's own row say. Letter,
 * mark and counts are said in words to whoever does not see them. *flags*: those too.
 */
function FileName({ file, flags = false }: { file: WorkChangeFile; flags?: boolean }) {
  const { added, removed } = file
  const about = t('webGithub.fileAbout', { status: statusText(file.status), added, removed })
  return (
    <>
      <span className="gr-letter" data-status={file.status} aria-hidden>
        {LETTERS[file.status]}
      </span>
      <span className="gr-path">
        <bdi>
          <Shown name>{file.path}</Shown>
        </bdi>
        <span className="sr-only">
          , {[about, ...(flags ? file.flags.map(flagText) : [])].join('. ')}
        </span>
      </span>
      {file.flags.length ? <TriangleAlert className="gr-flagged" aria-hidden /> : null}
      <span className="gr-counts" aria-hidden>
        {file.added ? <span className="gr-added">+{formatNumber(file.added)}</span> : null}
        {file.removed ? <span className="gr-removed">−{formatNumber(file.removed)}</span> : null}
      </span>
    </>
  )
}

function Line({ line }: { line: PatchLine }) {
  if (line.kind === 'part' || line.kind === 'about') {
    return (
      <div className="gr-line" data-kind={line.kind}>
        <span className="gr-text">
          <Shown>{line.text}</Shown>
        </span>
      </div>
    )
  }
  const sign = line.kind === 'add' ? '+' : line.kind === 'del' ? '−' : ''
  return (
    <div className="gr-line" data-kind={line.kind}>
      <span className="gr-no" data-side="old" aria-hidden>
        {line.old}
      </span>
      <span className="gr-no" data-side="new" aria-hidden>
        {line.new}
      </span>
      <span className="gr-sign" aria-hidden>
        {sign}
      </span>
      <span className="gr-text">
        {line.kind === 'same' ? null : (
          <span className="sr-only">
            {line.kind === 'add'
              ? t('webGithub.lineAdded', { number: line.new! })
              : t('webGithub.lineRemoved', { number: line.old! })}{' '}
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
  onSeen: (path: string) => void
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
      aria-label={t('webGithub.linesOf', { path: spelled(path) })}
      className="gr-lines"
      style={{ '--gr-digits': String(highest).length } as CSSProperties}
    >
      {complete(file, lines) ? (
        highest ? null : (
          <p className="gh-note gr-pad">{t('webGithub.fileNoLines')}</p>
        )
      ) : (
        <p role="alert" className="gr-warning gr-pad">
          <TriangleAlert aria-hidden />
          <span>{t('webGithub.fileDiffers', { added: file.added, removed: file.removed })}</span>
        </p>
      )}
      {lines.map((line, i) => (
        <Line key={i} line={line} />
      ))}
    </div>
  )
})

function Patch({
  change,
  file,
  onSeen,
}: {
  change: WorkChange
  file: WorkChangeFile
  onSeen: (path: string) => void
}) {
  const query = usePatch(change, file, true)
  if (query.data !== undefined) return <Lines text={query.data} file={file} onSeen={onSeen} />
  if (query.isError) {
    const unavailable = errorCode(query.error) === 'UNAVAILABLE'
    return (
      <ErrorState
        className="gr-pad"
        title={t('webGithub.linesError')}
        message={
          unavailable ? t('webGithub.linesUnavailable') : spelled(readErrorText(query.error))
        }
        onRetry={() => void query.refetch()}
        retrying={query.isFetching}
      />
    )
  }
  return (
    <LoadingRegion label={t('webGithub.linesLoading')} className="gr-pad flex flex-col gap-2">
      <Skeleton className="h-4 max-w-xs" />
      <Skeleton className="h-4 max-w-md" />
    </LoadingRegion>
  )
}

function File({
  change,
  file,
  open,
  onToggle,
  onSeen,
}: {
  change: WorkChange
  file: WorkChangeFile
  open: boolean
  onToggle: () => void
  onSeen: (path: string) => void
}) {
  const id = useId()
  return (
    <li className="gr-file" data-open={open || undefined}>
      <h3 className="gr-file-head">
        <button
          type="button"
          aria-expanded={open}
          aria-controls={open ? id : undefined}
          onClick={onToggle}
          className="gr-file-name target"
        >
          <ChevronDown aria-hidden className="gr-chevron" />
          <FileName file={file} />
        </button>
      </h3>
      {file.oldPath || file.flags.length || !startsOpen(file) ? (
        <ul role="list" className="gr-file-notes">
          {file.oldPath ? (
            <li>
              <bdi>{t('webGithub.fileFrom', { path: spelled(file.oldPath) })}</bdi>
            </li>
          ) : null}
          {file.flags.map((flag) => (
            <li key={flag} data-flag={flag}>
              <TriangleAlert aria-hidden />
              {flagText(flag)}
            </li>
          ))}
          {startsOpen(file) ? null : (
            <li>{t('webGithub.fileLong', { count: changedLines(file) })}</li>
          )}
        </ul>
      ) : null}
      {open ? (
        <div id={id} className="gr-file-body">
          <Patch change={change} file={file} onSeen={onSeen} />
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
  /** Lines of the file at this path were in view. */
  onSeen: (path: string) => void
  /** Past the files, for a keyboard that would go through all of them. */
  onSkip: () => void
}) {
  const { files } = change
  const [turned, setTurned] = useState<ReadonlySet<string>>(new Set())
  const [current, setCurrent] = useState(files[0]?.path)
  const root = useRef<HTMLUListElement>(null)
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
    // Its name sticks while its lines are read, so where the file starts is the file's.
    const target = root.current?.children[at]
    target?.querySelector('button')?.focus({ preventScroll: true })
    target?.scrollIntoView({ block: 'start' })
  }
  const list =
    files.length > 1 ? (
      <ul
        role="list"
        aria-label={t('webGithub.filesList')}
        onKeyDown={onListKeyDown}
        className="gr-list scroll-contained"
      >
        {files.map((file, at) => (
          <li key={file.path}>
            <button
              type="button"
              tabIndex={file.path === current ? undefined : -1}
              onFocus={() => setCurrent(file.path)}
              onClick={() => go(file, at)}
              className="gr-list-file target"
            >
              <FileName file={file} flags />
            </button>
          </li>
        ))}
      </ul>
    ) : null
  const side = (
    <>
      <p className="gh-note">
        {tPlural('webGithub.filesSum', files.length, {
          added: change.linesAdded,
          removed: change.linesRemoved,
        })}
      </p>
      {files.length > 1 ? (
        <button type="button" onClick={onSkip} className="gr-skip">
          {t('webGithub.filesSkip')}
        </button>
      ) : null}
      {list}
    </>
  )
  return (
    <Section area="files" title={t('webGithub.filesTitle')} side={side}>
      <ul role="list" ref={root} className="gr-files">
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
    </Section>
  )
}
