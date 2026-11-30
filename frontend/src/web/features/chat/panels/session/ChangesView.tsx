import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { ArrowLeft, FileDiff, FileWarning, GitCompare, RefreshCw } from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { useRpc } from '@/app/providers'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webSession'
import { highlightSource } from '@/lib/code-highlight'
import { cn } from '@/lib/utils'
import { EmptyState, ErrorState, Skeleton } from '@/web/components/ui/states'
import { SimpleTooltip } from '@/web/components/ui/tooltip'
import '@/web/styles/session-panel.css'
import '@/web/styles/workspace-panel.css'
import { useElementSize } from '../hooks'
import {
  changeStatus,
  changesReason,
  count,
  fileId,
  fileSignature,
  firstFile,
  formatBytes,
  shownPath,
  type ChangedFileWire,
  type ChangeStatus,
  type FileDiffWire,
} from './changes'
import { plain } from './text'
import { diffQueryKey, type SessionChanges } from './use-session-children'

/** Side by side from this width; the list sits above the diff below it. */
export const CHANGES_SPLIT_MIN_WIDTH = 620

const STATUS_LABEL: Record<ChangeStatus, () => string> = {
  added: () => t('webSession.changesStatusAdded'),
  modified: () => t('webSession.changesStatusModified'),
  deleted: () => t('webSession.changesStatusDeleted'),
  renamed: () => t('webSession.changesStatusRenamed'),
}

const STATUS_LETTER: Record<ChangeStatus, string> = {
  added: 'A',
  modified: 'M',
  deleted: 'D',
  renamed: 'R',
}

function splitPath(path: string): { dir: string; name: string } {
  const at = path.lastIndexOf('/')
  return at < 0 ? { dir: '', name: path } : { dir: path.slice(0, at + 1), name: path.slice(at + 1) }
}

function Unavailable({ reason }: { reason: unknown }) {
  const kind = changesReason(reason)
  const copy =
    kind === 'disabled'
      ? [t('webSession.changesDisabledTitle'), t('webSession.changesDisabledBody')]
      : kind === 'git_missing'
        ? [t('webSession.changesGitMissingTitle'), t('webSession.changesGitMissingBody')]
        : kind === 'error'
          ? [t('webSession.changesErrorTitle'), t('webSession.changesErrorBody')]
          : [t('webSession.changesNoneTitle'), t('webSession.changesNoneBody')]
  return (
    <div className="ws-state">
      <EmptyState
        size="sm"
        icon={kind === 'no_checkpoints' ? <GitCompare /> : <FileWarning />}
        title={copy[0]!}
        description={copy[1]}
      />
    </div>
  )
}

function FileRow({
  file,
  selected,
  onSelect,
}: {
  file: ChangedFileWire
  selected: boolean
  onSelect(): void
}) {
  const status = changeStatus(file.status)
  const path = shownPath(file)
  const { dir, name } = splitPath(path)
  const from = file.old_path ? plain(file.old_path) : null
  const counts = file.binary
    ? t('webSession.changesBinary')
    : t('webSession.changesFileCounts', { added: count(file.added), removed: count(file.removed) })
  return (
    <button
      type="button"
      aria-current={selected || undefined}
      aria-label={`${t('webSession.changesFileLabel', {
        path,
        status: STATUS_LABEL[status](),
      })}. ${counts}`}
      title={from ? `${path}\n${t('webSession.changesRenamedFrom', { path: from })}` : path}
      onClick={onSelect}
      className="ws-change-file target"
    >
      <span className="ws-change-status" data-status={status} aria-hidden>
        {STATUS_LETTER[status]}
      </span>
      <span className="ws-change-path" aria-hidden>
        {dir ? <span className="ws-change-dir">{dir}</span> : null}
        <span className="ws-change-name">{name}</span>
      </span>
      <span className="ws-session-counts" aria-hidden>
        {file.binary ? (
          <span className="ws-change-binary">{t('webSession.changesBinary')}</span>
        ) : (
          <>
            {/* A zero says nothing a status letter does not. */}
            {count(file.added) > 0 ? (
              <span className="ws-count-added">+{count(file.added)}</span>
            ) : null}
            {count(file.removed) > 0 ? (
              <span className="ws-count-removed">−{count(file.removed)}</span>
            ) : null}
          </>
        )}
      </span>
    </button>
  )
}

function DiffBody({ sessionKey, file }: { sessionKey: string; file: ChangedFileWire }) {
  const rpc = useRpc()
  const query = useQuery({
    queryKey: diffQueryKey(sessionKey, fileId(file), fileSignature(file)),
    enabled: !file.binary,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<FileDiffWire>('checkpoints.diff', {
        key: sessionKey,
        path: file.path,
        ...(file.root ? { root: file.root } : {}),
      })
    },
    // The open diff stays on screen, scroll and all, while a changed file's is read again.
    placeholderData: keepPreviousData,
    staleTime: 30_000,
    retry: false,
  })
  const text = query.data?.text ?? ''
  // Display only: bidi controls could make a file name in the diff read as another.
  const html = useMemo(() => highlightSource(plain(text), 'diff'), [text])
  const shownBytes = useMemo(() => new TextEncoder().encode(text).length, [text])
  const path = shownPath(file)
  const totalBytes = query.data?.total_bytes

  if (file.binary || query.data?.binary) {
    return (
      <div className="ws-state">
        <EmptyState
          size="sm"
          icon={<FileDiff />}
          title={t('webSession.changesBinaryTitle')}
          description={t('webSession.changesBinaryBody')}
        />
      </div>
    )
  }
  if (query.isPending) {
    return (
      <div className="flex flex-col gap-2 p-1" aria-busy="true">
        <span className="sr-only">{t('webSession.changesDiffLoading')}</span>
        {[80, 64, 72, 50].map((width, i) => (
          <Skeleton key={i} className="h-4" style={{ width: `${width}%` }} />
        ))}
      </div>
    )
  }
  if (query.isError) {
    const gone =
      (query.error as { details?: { code?: unknown } } | null)?.details?.code ===
      'checkpoints.unknown_path'
    return (
      <ErrorState
        title={t('webSession.changesDiffFailed')}
        message={
          gone
            ? t('webSession.changesDiffGone')
            : query.error instanceof Error
              ? query.error.message
              : undefined
        }
        onRetry={() => void query.refetch()}
        retrying={query.isFetching}
      />
    )
  }
  if (query.data?.available === false) return <Unavailable reason={query.data.reason} />
  if (!text.trim()) {
    return (
      <div className="ws-state">
        <EmptyState
          size="sm"
          icon={<FileDiff />}
          title={t('webSession.changesNoTextTitle')}
          description={t('webSession.changesNoTextBody')}
        />
      </div>
    )
  }
  return (
    <>
      {query.data?.truncated ? (
        <p role="note" className="ws-note ws-changes-note">
          <FileWarning aria-hidden />
          {typeof totalBytes === 'number' && totalBytes > shownBytes
            ? t('webSession.changesTruncatedOf', {
                shown: formatBytes(shownBytes),
                total: formatBytes(totalBytes),
              })
            : t('webSession.changesTruncated')}
        </p>
      ) : null}
      <div
        role="region"
        aria-label={t('webSession.changesDiff', { path })}
        tabIndex={0}
        className="ws-code ws-diff scroll-contained"
      >
        <pre className="ws-code-text">
          <code
            className="hljs"
            // Escaped text and hljs spans only (highlightSource sanitizes).
            dangerouslySetInnerHTML={{ __html: html }}
          />
        </pre>
      </div>
    </>
  )
}

/** Up and Down move between files, Home and End to the ends. */
function onFilesKeyDown(e: KeyboardEvent<HTMLUListElement>) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return
  const rows = [...e.currentTarget.querySelectorAll<HTMLElement>('.ws-change-file')]
  const at = rows.indexOf(document.activeElement as HTMLElement)
  if (at < 0) return
  e.preventDefault()
  const next =
    e.key === 'Home'
      ? 0
      : e.key === 'End'
        ? rows.length - 1
        : Math.max(0, Math.min(rows.length - 1, at + (e.key === 'ArrowDown' ? 1 : -1)))
  rows[next]?.focus()
}

/**
 * The session's changed files and the selected file's unified diff, taken
 * between the same two trees as the summary. A binary file, a diff cut at the
 * gateway's cap and a session with no checkpoints each say so.
 */
export function ChangesView({
  sessionKey,
  changes,
  onBack,
}: {
  sessionKey: string
  changes: SessionChanges
  onBack(): void
}) {
  const box = useRef<HTMLDivElement>(null)
  const back = useRef<HTMLButtonElement>(null)
  const { width } = useElementSize(box)
  const split = width >= CHANGES_SPLIT_MIN_WIDTH
  const summary = changes.summary
  const files = useMemo(() => summary?.files ?? [], [summary])
  const [picked, setPicked] = useState<string | null>(null)
  const selected = files.find((file) => fileId(file) === picked) ?? firstFile(files)

  useEffect(() => back.current?.focus(), [])

  let body: React.ReactNode
  if (changes.phase === 'loading') {
    body = (
      <div className="flex flex-col gap-2 p-3" aria-hidden>
        <Skeleton className="h-5 w-3/4" />
        <Skeleton className="h-5 w-2/3" />
      </div>
    )
  } else if (changes.phase === 'error' || !summary) {
    body = (
      <div className="p-3">
        <ErrorState
          title={t('webSession.sessionChangesFailed')}
          message={changes.error instanceof Error ? changes.error.message : undefined}
          onRetry={changes.retry}
          retrying={changes.retrying}
        />
      </div>
    )
  } else if (summary.available === false) {
    body = <Unavailable reason={summary.reason} />
  } else if (files.length === 0) {
    body = (
      <div className="ws-state">
        <EmptyState
          size="sm"
          icon={<GitCompare />}
          title={t('webSession.changesCleanTitle')}
          description={t('webSession.changesCleanBody')}
        />
      </div>
    )
  } else {
    const total = count(summary.files_changed)
    body = (
      <div className={cn('ws-changes-body', split && 'ws-changes-body--split')}>
        <div className="ws-changes-files">
          <ul
            aria-label={t('webSession.changesFiles')}
            onKeyDown={onFilesKeyDown}
            className="ws-changes-list scroll-contained"
          >
            {files.map((file) => (
              <li key={fileId(file)}>
                <FileRow
                  file={file}
                  selected={selected ? fileId(selected) === fileId(file) : false}
                  onSelect={() => setPicked(fileId(file))}
                />
              </li>
            ))}
          </ul>
          {summary.files_truncated ? (
            <p className="ws-session-note">
              {t('webSession.changesFilesTruncated', { shown: files.length, total })}
            </p>
          ) : null}
        </div>
        <div className="ws-changes-diff">
          {selected ? (
            <>
              <p className="ws-changes-diff-path" title={shownPath(selected)}>
                {shownPath(selected)}
                {selected.old_path ? (
                  <span className="ws-change-dir">
                    {` · ${t('webSession.changesRenamedFrom', { path: plain(selected.old_path) })}`}
                  </span>
                ) : null}
              </p>
              <DiffBody key={fileId(selected)} sessionKey={sessionKey} file={selected} />
            </>
          ) : (
            <EmptyState size="sm" icon={<FileDiff />} title={t('webSession.changesSelect')} />
          )}
        </div>
      </div>
    )
  }

  return (
    <div ref={box} className="ws-changes">
      <div className="ws-viewer-bar">
        <button ref={back} type="button" onClick={onBack} className="ws-back target">
          <ArrowLeft aria-hidden />
          {t('webSession.changesBack')}
        </button>
        <div className="ws-viewer-title">
          <p className="ws-viewer-name">{t('webSession.changesTitle')}</p>
          {summary && summary.available !== false ? (
            <p className="ws-viewer-meta">
              {tPlural('webSession.changesSummary', count(summary.files_changed), {
                added: count(summary.added),
                removed: count(summary.removed),
              })}
              {summary.partial ? ` · ${t('webSession.sessionChangesPartial')}` : null}
            </p>
          ) : null}
        </div>
        <div className="ws-viewer-actions">
          <SimpleTooltip side="bottom" label={t('webSession.changesRefresh')}>
            <button
              type="button"
              aria-label={t('webSession.changesRefresh')}
              onClick={changes.refresh}
              className={cn('ws-icon-button target', changes.retrying && 'ws-spinning')}
            >
              <RefreshCw />
            </button>
          </SimpleTooltip>
        </div>
      </div>
      {body}
    </div>
  )
}
