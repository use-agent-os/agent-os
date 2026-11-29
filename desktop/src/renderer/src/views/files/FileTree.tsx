import { useFolderEntries } from '@/lib/workspace-files-view'
import { failureKind, formatModified, type FileEntry, type Listing } from '@/lib/workspace-files'
import {
  ChevronRight,
  File,
  FileCode,
  FileImage,
  FileText,
  Folder,
  FolderOpen,
  Link2,
  LoaderCircle,
  type LucideIcon,
} from 'lucide-react'
import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from 'react'
import { t } from '~/i18n'
import { LinkButton, WAIT_DELAY_MS } from '~/views/workspace/parts'
import { blockedReason, blockedShort, fileAge, FRESH_MS } from './logic'
import { fill } from './text'

export interface TreeProps {
  agentId: string
  query: string
  expanded: ReadonlySet<string>
  /** The previewed file. */
  selected: string | null
  /** The folder a reveal (or a breadcrumb) last showed; it wears a resting tint. */
  current: string | null
  /** The row a reveal just landed on: it answers once. */
  revealed: string | null
  /** The clock the ages are read against (ticks every 30 s while the tab is active). */
  now: number
  onToggle(path: string): void
  onOpen(entry: FileEntry): void
}

const ROW_SELECTOR = '[data-tree-row]'

/** True once `ms` has passed since mount: a fast answer never flashes a wait. */
function useDelayed(ms = WAIT_DELAY_MS): boolean {
  const [shown, setShown] = useState(false)
  useEffect(() => {
    const id = window.setTimeout(() => setShown(true), ms)
    return () => window.clearTimeout(id)
  }, [ms])
  return shown
}

/** The first listing's placeholder: six pulsing bars, after the wait delay. */
export function TreeSkeleton() {
  const shown = useDelayed()
  return (
    <div className="files-skeleton" role="status" aria-label={t('files.loading')}>
      {shown
        ? [62, 48, 74, 40, 56, 66].map((w, i) => <span key={i} style={{ width: `${w}%` }} />)
        : null}
    </div>
  )
}

/**
 * The workspace as an outline. Each open folder reads its own listing, so a
 * large tree costs only what is disclosed. One tab stop; the arrow keys walk
 * the visible rows, Right opens a folder or steps into it, Left closes it or
 * steps to its parent, Enter and Space open (a button's own activation).
 */
export function FileTree(props: TreeProps) {
  const ref = useRef<HTMLDivElement>(null)
  const root = useFolderEntries(props.agentId, '', props.query, props.expanded)

  // One tab stop: the selected row, else the folder a reveal showed, else the first.
  useEffect(() => {
    const rows = Array.from(ref.current?.querySelectorAll<HTMLElement>(ROW_SELECTOR) ?? [])
    const target =
      rows.find((row) => row.getAttribute('aria-selected') === 'true') ??
      rows.find((row) => row.dataset.current === 'true') ??
      rows[0]
    for (const row of rows) row.tabIndex = row === target ? 0 : -1
  })

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const rows = Array.from(ref.current?.querySelectorAll<HTMLElement>(ROW_SELECTOR) ?? [])
    const current = (event.target as HTMLElement).closest<HTMLElement>(ROW_SELECTOR)
    if (!current || rows.length === 0) return
    const index = rows.indexOf(current)
    const focus = (next: number) => rows[Math.max(0, Math.min(rows.length - 1, next))]?.focus()
    const depth = Number(current.dataset.depth ?? 0)
    const isDir = current.dataset.type === 'directory'
    const isOpen = current.getAttribute('aria-expanded') === 'true'
    const blocked = current.getAttribute('aria-disabled') === 'true'
    switch (event.key) {
      case 'ArrowDown':
        focus(index + 1)
        break
      case 'ArrowUp':
        focus(index - 1)
        break
      case 'Home':
        focus(0)
        break
      case 'End':
        focus(rows.length - 1)
        break
      case 'ArrowRight': {
        if (!isDir || blocked) break
        if (!isOpen) props.onToggle(current.dataset.path ?? '')
        else if (Number(rows[index + 1]?.dataset.depth ?? -1) > depth) focus(index + 1)
        break
      }
      case 'ArrowLeft': {
        if (isDir && isOpen) {
          props.onToggle(current.dataset.path ?? '')
          break
        }
        for (let i = index - 1; i >= 0; i -= 1) {
          if (Number(rows[i]?.dataset.depth ?? 0) < depth) {
            rows[i]?.focus()
            break
          }
        }
        break
      }
      default:
        return
    }
    event.preventDefault()
  }

  let body
  if (root.listing.isPending) body = <TreeSkeleton />
  else if (root.listing.isError) body = <FolderFailure listing={root.listing} depth={0} />
  else body = <TreeLevel listing={root.listing.data} entries={root.entries} depth={0} {...props} />

  return (
    <div
      ref={ref}
      className="files-tree__scroll"
      role="tree"
      aria-label={t('files.tree')}
      onKeyDown={onKeyDown}
    >
      {body}
    </div>
  )
}

/** The CSS depth of a folder's lines: indented to the folder's children. */
const hintStyle = (depth: number) => ({ '--depth': Math.max(0, depth - 1) }) as CSSProperties

function TreeLevel({
  listing,
  entries,
  depth,
  ...props
}: TreeProps & { listing: Listing; entries: FileEntry[]; depth: number }) {
  const filtering = props.query.trim() !== ''
  if (entries.length === 0) {
    // Under a filter a folder with nothing to show is hidden by its parent;
    // only the top level says that nothing matches.
    if (filtering && depth > 0) return null
    return (
      <p
        className="files-tree__hint"
        style={hintStyle(depth)}
        role={filtering ? 'status' : undefined}
      >
        {filtering ? t('files.empty.filter') : t('files.empty.folder')}
      </p>
    )
  }
  return (
    <>
      {entries.map((entry) => (
        <TreeRow key={entry.path} entry={entry} depth={depth} {...props} />
      ))}
      {listing.truncated ? (
        <p className="files-tree__hint" style={hintStyle(depth)} role="status">
          {fill(t('files.truncated'), {
            shown: listing.entries.length,
            total: Math.max(listing.total, listing.entries.length),
          })}
        </p>
      ) : null}
    </>
  )
}

const KIND_ICON: Record<string, LucideIcon> = {
  markdown: FileText,
  text: FileText,
  code: FileCode,
  image: FileImage,
  pdf: FileText,
  other: File,
}

function TreeRow({ entry, depth, ...props }: TreeProps & { entry: FileEntry; depth: number }) {
  const isDir = entry.type === 'directory'
  const open = isDir && props.expanded.has(entry.path)
  const selected = !isDir && props.selected === entry.path
  const blocked = blockedReason(entry)
  const short = blockedShort(entry)
  const Icon = isDir
    ? open
      ? FolderOpen
      : Folder
    : entry.type === 'symlink' || (!entry.openable && entry.reason === 'symlink')
      ? Link2
      : (KIND_ICON[entry.kind ?? 'other'] ?? File)
  const showAge = !isDir && !blocked && entry.mtimeMs !== undefined && entry.mtimeMs > 0
  const fresh = showAge && props.now - (entry.mtimeMs ?? 0) < FRESH_MS

  return (
    <>
      <button
        type="button"
        role="treeitem"
        data-tree-row
        data-path={entry.path}
        data-type={entry.type}
        data-depth={depth}
        data-current={props.current === entry.path ? 'true' : undefined}
        data-revealed={props.revealed === entry.path ? 'true' : undefined}
        className="files-row app-no-drag"
        style={{ '--depth': depth } as CSSProperties}
        aria-label={entry.name}
        aria-level={depth + 1}
        aria-expanded={isDir ? open : undefined}
        aria-selected={selected}
        aria-disabled={blocked ? true : undefined}
        aria-description={blocked ? t(blocked) : undefined}
        title={blocked ? t(blocked) : entry.name}
        tabIndex={-1}
        onClick={() => {
          if (blocked) return
          if (isDir) props.onToggle(entry.path)
          else props.onOpen(entry)
        }}
      >
        <ChevronRight
          className="files-row__chevron"
          data-open={open}
          data-hidden={!isDir}
          strokeWidth={2}
          aria-hidden
        />
        <Icon className="files-row__icon" strokeWidth={1.75} aria-hidden />
        <span className="files-row__name">{entry.name}</span>
        {blocked && short ? (
          <span className="files-row__why" aria-hidden>
            {t(short)}
          </span>
        ) : showAge ? (
          <span
            className="files-row__age"
            data-fresh={fresh ? 'true' : undefined}
            title={fill(t('files.age.title'), { when: formatModified(entry.mtimeMs) })}
            aria-hidden
          >
            {fileAge(entry.mtimeMs ?? 0, props.now, t('files.age.now'))}
          </span>
        ) : null}
      </button>
      {open ? <TreeBranch path={entry.path} depth={depth + 1} {...props} /> : null}
    </>
  )
}

function TreeBranch({ path, depth, ...props }: TreeProps & { path: string; depth: number }) {
  const folder = useFolderEntries(props.agentId, path, props.query, props.expanded)
  if (folder.listing.isPending) return <FolderLoading depth={depth} />
  if (folder.listing.isError) return <FolderFailure listing={folder.listing} depth={depth} />
  return (
    <TreeLevel listing={folder.listing.data} entries={folder.entries} depth={depth} {...props} />
  )
}

function FolderLoading({ depth }: { depth: number }) {
  const shown = useDelayed()
  return (
    <p className="files-tree__hint" style={hintStyle(depth)} role="status">
      {shown ? (
        <>
          <LoaderCircle className="files-spin" size={12} strokeWidth={2} aria-hidden />
          {t('files.loading')}
        </>
      ) : null}
    </p>
  )
}

function FolderFailure({
  listing,
  depth,
}: {
  listing: { error: unknown; refetch(): unknown }
  depth: number
}) {
  const kind = failureKind(listing.error)
  // A refusal (hidden, unsafe) will not change on a retry; a fault might.
  const refused = kind === 'denied' || kind === 'unsafe'
  return (
    <p className="files-tree__hint" style={hintStyle(depth)} role="alert" data-tone="danger">
      {refused ? t('files.folder.denied') : t('files.folder.failed')}
      {refused ? null : (
        <LinkButton onClick={() => void listing.refetch()}>{t('files.retry')}</LinkButton>
      )}
    </p>
  )
}
