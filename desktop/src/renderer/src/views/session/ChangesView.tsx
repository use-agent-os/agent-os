import {
  ArrowLeft,
  FileDiff,
  FileWarning,
  GitCompare,
  RefreshCw,
  TriangleAlert,
} from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  changeStatus,
  changesReason,
  count,
  fileId,
  firstFile,
  formatBytes,
  shownPath,
  type ChangedFileWire,
} from '@/lib/session-panel/changes'
import { blockSize, highlightDiffBlocks, widestLine } from '@/lib/session-panel/diff-blocks'
import { plain } from '@/lib/session-panel/text'
import {
  diffGone,
  useFileDiff,
  type SessionChanges,
} from '@/lib/session-panel/use-session-children'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'
import { fill } from '~/views/files/text'
import { IconButton, Note, StateScreen, Wait } from '~/views/workspace/parts'
import {
  CHANGE_LETTER,
  changeLabel,
  changesSummary,
  errorText,
  rovingRow,
  splitPath,
  UNAVAILABLE,
} from './logic'

function Unavailable({ reason }: { reason: unknown }) {
  const kind = changesReason(reason)
  const copy = UNAVAILABLE[kind]
  return (
    <StateScreen
      icon={kind === 'no_checkpoints' ? GitCompare : FileWarning}
      tone={kind === 'error' ? 'danger' : kind === 'git_missing' ? 'warn' : undefined}
      title={t(copy.title)}
      body={t(copy.body)}
    />
  )
}

function FileRow({
  file,
  selected,
  onSelect,
}: {
  file: ChangedFileWire
  selected: boolean
  onSelect: () => void
}) {
  const status = changeStatus(file.status)
  const path = shownPath(file)
  const { dir, name } = splitPath(path)
  const from = file.old_path ? plain(file.old_path) : null
  const added = count(file.added)
  const removed = count(file.removed)
  const counts = file.binary
    ? t('sessionTab.diff.binary')
    : fill(t('sessionTab.diff.file.counts'), { added, removed })
  const renamed = from ? fill(t('sessionTab.diff.renamedFrom'), { path: from }) : null
  return (
    <button
      type="button"
      className="sv-row sv-file"
      aria-current={selected ? 'true' : undefined}
      aria-label={fill(t('sessionTab.diff.file.label'), {
        path,
        status: changeLabel(status),
        counts,
      })}
      title={renamed ? `${path}\n${renamed}` : path}
      onClick={onSelect}
    >
      <span className="sv-file__status" data-status={status} aria-hidden="true">
        {CHANGE_LETTER[status]}
      </span>
      <span className="sv-file__path" aria-hidden="true">
        {dir ? <span className="sv-file__dir">{dir}</span> : null}
        <span className="sv-file__name">{name}</span>
      </span>
      <span className="sv-counts" aria-hidden="true">
        {file.binary ? (
          <span className="sv-file__binary">{t('sessionTab.diff.binary')}</span>
        ) : (
          <>
            {/* A zero says nothing a status letter does not. */}
            {added > 0 ? <span className="sv-added">+{added}</span> : null}
            {removed > 0 ? <span className="sv-removed">−{removed}</span> : null}
          </>
        )}
      </span>
    </button>
  )
}

function DiffBody({ sessionKey, file }: { sessionKey: string; file: ChangedFileWire }) {
  const query = useFileDiff(sessionKey, file)
  const text = query.data?.text ?? ''
  // The tab stop of `.sv-diff__src` (session.css).
  const blocks = useMemo(() => highlightDiffBlocks(text, 4), [text])
  const widest = useMemo(() => widestLine(blocks), [blocks])
  const shownBytes = useMemo(() => new TextEncoder().encode(text).length, [text])
  const path = shownPath(file)
  const totalBytes = query.data?.total_bytes

  if (file.binary || query.data?.binary) {
    return (
      <StateScreen
        icon={FileDiff}
        title={t('sessionTab.diff.binary.title')}
        body={t('sessionTab.diff.binary.body')}
      />
    )
  }
  if (query.isPending) return <Wait label={t('sessionTab.diff.loading')} />
  if (query.isError) {
    return (
      <StateScreen
        icon={TriangleAlert}
        tone="danger"
        title={t('sessionTab.diff.failed.title')}
        body={diffGone(query.error) ? t('sessionTab.diff.gone') : undefined}
        detail={diffGone(query.error) ? undefined : errorText(query.error)}
        actions={
          <Button
            aria-disabled={query.isFetching || undefined}
            onClick={query.isFetching ? undefined : () => void query.refetch()}
          >
            {t('files.retry')}
          </Button>
        }
      />
    )
  }
  if (query.data?.available === false) return <Unavailable reason={query.data.reason} />
  if (!text.trim()) {
    return (
      <StateScreen
        icon={FileDiff}
        title={t('sessionTab.diff.noText.title')}
        body={t('sessionTab.diff.noText.body')}
      />
    )
  }
  return (
    <>
      {query.data?.truncated ? (
        <Note
          icon={FileWarning}
          text={
            typeof totalBytes === 'number' && totalBytes > shownBytes
              ? fill(t('sessionTab.diff.truncatedOf'), {
                  shown: formatBytes(shownBytes),
                  total: formatBytes(totalBytes),
                })
              : t('sessionTab.diff.truncated')
          }
        />
      ) : null}
      <div
        className="sv-diff"
        role="region"
        aria-label={fill(t('sessionTab.diff.region'), { path })}
        tabIndex={0}
        data-selectable
      >
        <pre className="sv-diff__src" data-widest={widest}>
          {blocks.map((block, i) => (
            <code
              key={i}
              className="hljs sv-diff__block"
              style={blockSize(block)}
              // highlight.js output: escaped text in its own class-only spans.
              dangerouslySetInnerHTML={{ __html: block.html }}
            />
          ))}
        </pre>
      </div>
    </>
  )
}

/**
 * The session's changed files and the selected file's unified diff, taken
 * between the same two trees as the summary. The list sits above the diff
 * in a narrow pane and beside it from 620 px (session.css). A binary file,
 * a diff cut at the engine's cap and a session with no checkpoints each say
 * so. Renders `.sv` as the only child of its pane.
 */
export function ChangesView({
  sessionKey,
  changes,
  onBack,
}: {
  sessionKey: string
  changes: SessionChanges
  onBack: () => void
}) {
  const back = useRef<HTMLButtonElement>(null)
  const summary = changes.summary
  const files = useMemo(() => summary?.files ?? [], [summary])
  const [picked, setPicked] = useState<string | null>(null)
  const selected = files.find((file) => fileId(file) === picked) ?? firstFile(files)

  useEffect(() => back.current?.focus({ preventScroll: true }), [])

  let body: React.ReactNode
  if (changes.phase === 'loading') {
    body = <Wait label={t('sessionTab.changes.loading')} />
  } else if (changes.phase === 'error' || !summary) {
    body = (
      <StateScreen
        icon={TriangleAlert}
        tone="danger"
        title={t('sessionTab.changes.failed')}
        detail={errorText(changes.error)}
        actions={
          <Button
            aria-disabled={changes.retrying || undefined}
            onClick={changes.retrying ? undefined : changes.retry}
          >
            {t('files.retry')}
          </Button>
        }
      />
    )
  } else if (summary.available === false) {
    body = <Unavailable reason={summary.reason} />
  } else if (files.length === 0) {
    body = (
      <StateScreen
        icon={GitCompare}
        title={t('sessionTab.diff.clean.title')}
        body={t('sessionTab.diff.clean.body')}
      />
    )
  } else {
    body = (
      <div className="sv-changes">
        <div className="sv-changes__files">
          <ul
            className="sv-list"
            aria-label={t('sessionTab.diff.files')}
            onKeyDown={(event) => {
              const next = rovingRow(
                event.currentTarget,
                '.sv-file',
                event.key,
                document.activeElement,
              )
              if (!next) return
              event.preventDefault()
              next.focus()
            }}
          >
            {files.map((file) => (
              <li key={fileId(file)} className="sv-changes__item">
                <FileRow
                  file={file}
                  selected={selected ? fileId(selected) === fileId(file) : false}
                  onSelect={() => setPicked(fileId(file))}
                />
              </li>
            ))}
          </ul>
          {summary.files_truncated ? (
            <p className="sv-note">
              {fill(t('sessionTab.diff.filesTruncated'), {
                shown: files.length,
                total: count(summary.files_changed),
              })}
            </p>
          ) : null}
        </div>
        {selected ? (
          <div className="sv-changes__diff">
            <p className="sv-changes__path" title={shownPath(selected)}>
              {shownPath(selected)}
              {selected.old_path ? (
                <span className="sv-file__dir">
                  {` · ${fill(t('sessionTab.diff.renamedFrom'), { path: plain(selected.old_path) })}`}
                </span>
              ) : null}
            </p>
            <DiffBody key={fileId(selected)} sessionKey={sessionKey} file={selected} />
          </div>
        ) : null}
      </div>
    )
  }

  return (
    <div className="sv" data-view="changes">
      <div className="sv-bar">
        <IconButton
          ref={back}
          icon={ArrowLeft}
          label={t('sessionTab.diff.back')}
          onClick={onBack}
        />
        <div className="sv-bar__title">
          <h3 className="sv-bar__name">{t('sessionTab.diff.title')}</h3>
          {summary && summary.available !== false ? (
            <p className="sv-bar__meta">
              {changesSummary(
                count(summary.files_changed),
                count(summary.added),
                count(summary.removed),
              )}
              {summary.partial ? ` · ${t('sessionTab.changes.partial')}` : null}
            </p>
          ) : null}
        </div>
        <IconButton
          icon={RefreshCw}
          label={t('sessionTab.diff.refresh')}
          // The user's own refresh only: a background poll does not spin it.
          busy={changes.refreshing}
          data-spinning={changes.refreshing ? 'true' : undefined}
          onClick={changes.refresh}
        />
      </div>
      {body}
    </div>
  )
}
