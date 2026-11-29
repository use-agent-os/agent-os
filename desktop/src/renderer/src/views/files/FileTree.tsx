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
import {
  createContext,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type ReactNode,
} from 'react'
import { createPortal } from 'react-dom'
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

/**
 * Give the tree its one tab stop: `focused` when it is one of its rows,
 * else the selected row, else the folder a reveal showed, else the first.
 */
function placeStop(tree: HTMLElement | null, focused: Element | null) {
  const rows = Array.from(tree?.querySelectorAll<HTMLElement>(ROW_SELECTOR) ?? [])
  const target =
    rows.find((row) => row === focused) ??
    rows.find((row) => row.getAttribute('aria-selected') === 'true') ??
    rows.find((row) => row.dataset.current === 'true') ??
    rows[0]
  for (const row of rows) row.tabIndex = row === target ? 0 : -1
}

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
 * Where a folder's lines are said. Inside the tree only rows may be exposed
 * (ARIA owns nothing else under `tree`), so a line that belongs to an open
 * folder is drawn in place but hidden from assistive tech, describes its
 * folder's row, and is said once through a live region outside the tree.
 */
interface LiveRegions {
  status: HTMLElement | null
  alert: HTMLElement | null
}
const Live = createContext<LiveRegions>({ status: null, alert: null })

/** A line's words, said through one of the tree's live regions. */
function Said({ children, alert = false }: { children: ReactNode; alert?: boolean }) {
  const live = useContext(Live)
  const target = alert ? live.alert : live.status
  // An alert is announced as it is inserted; a status through its region.
  return target
    ? createPortal(<span role={alert ? 'alert' : undefined}>{children}</span>, target)
    : null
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
  const [status, setStatus] = useState<HTMLElement | null>(null)
  const [alert, setAlert] = useState<HTMLElement | null>(null)
  const live = useMemo(() => ({ status, alert }), [status, alert])

  // One tab stop: the focused row while focus is in the tree, else the
  // selected row, else the folder a reveal showed, else the first. Placed
  // after every render (rows come and go) and whenever focus moves to a row
  // or leaves the tree (the arrow keys move focus without a render).
  useEffect(() => {
    const active = document.activeElement
    placeStop(ref.current, active instanceof HTMLElement ? active : null)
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

  // The top level's own lines stand outside the tree, with their roles: they
  // belong to no row (the first listing, nothing matching, a cut root).
  let body: ReactNode
  if (root.listing.isPending) body = <TreeSkeleton />
  else if (root.listing.isError) body = <FolderFailure listing={root.listing} depth={0} />
  else {
    const hint = levelHint(root.listing.data, root.entries, props.query)
    body = (
      <>
        {root.entries.length > 0 ? (
          <div className="files-tree__rows" role="tree" aria-label={t('files.tree')}>
            <TreeLevel listing={root.listing.data} entries={root.entries} depth={0} {...props} />
          </div>
        ) : null}
        {hint ? (
          <p className="files-tree__hint" style={hintStyle(0)} role={hint.role}>
            {hint.text}
          </p>
        ) : null}
      </>
    )
  }

  return (
    <Live.Provider value={live}>
      <div
        ref={ref}
        className="files-tree__scroll"
        onKeyDown={onKeyDown}
        onFocus={(event) => placeStop(ref.current, event.target)}
        onBlur={(event) => {
          const next = event.relatedTarget
          if (!(next instanceof Node && event.currentTarget.contains(next))) {
            placeStop(ref.current, null)
          }
        }}
      >
        {body}
      </div>
      <div className="sr-only" role="status" ref={setStatus} />
      <div className="sr-only" ref={setAlert} />
    </Live.Provider>
  )
}

/** The CSS depth of a folder's lines: indented to the folder's children. */
const hintStyle = (depth: number) => ({ '--depth': Math.max(0, depth - 1) }) as CSSProperties

/** A level's own line after its rows: nothing in it, nothing matching, or cut short. */
function levelHint(
  listing: Listing,
  entries: FileEntry[],
  query: string,
): { text: string; role?: 'status' } | null {
  const filtering = query.trim() !== ''
  if (entries.length === 0) {
    return filtering
      ? { text: t('files.empty.filter'), role: 'status' }
      : { text: t('files.empty.folder') }
  }
  if (listing.truncated) {
    return {
      text: fill(t('files.truncated'), {
        shown: listing.entries.length,
        total: Math.max(listing.total, listing.entries.length),
      }),
      role: 'status',
    }
  }
  return null
}

/** Whether an open folder draws a line of its own under its rows (it describes the folder). */
function folderHasLine(
  listing: { isPending: boolean; isError: boolean; data?: Listing },
  entries: FileEntry[],
  query: string,
): boolean {
  if (listing.isPending || listing.isError || !listing.data) return true
  // Under a filter a folder with nothing to show is hidden by its parent.
  if (entries.length === 0 && query.trim() !== '') return false
  return levelHint(listing.data, entries, query) !== null
}

function TreeLevel({
  listing,
  entries,
  depth,
  lineId,
  ...props
}: TreeProps & { listing: Listing; entries: FileEntry[]; depth: number; lineId?: string }) {
  // The top level's line is drawn by the tree itself, outside it.
  const hint = depth > 0 ? levelHint(listing, entries, props.query) : null
  const filtering = props.query.trim() !== ''
  if (entries.length === 0 && filtering && depth > 0) return null
  return (
    <>
      {entries.map((entry) => (
        <TreeRow key={entry.path} entry={entry} depth={depth} {...props} />
      ))}
      {hint ? (
        <p className="files-tree__hint" style={hintStyle(depth)} id={lineId} aria-hidden="true">
          {hint.text}
          {hint.role ? <Said>{hint.text}</Said> : null}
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

type RowProps = TreeProps & { entry: FileEntry; depth: number }

function TreeRow(props: RowProps) {
  return props.entry.type === 'directory' ? <FolderRow {...props} /> : <RowButton {...props} />
}

/** What an open folder's listing says about its row: busy while read, described by its line. */
interface FolderLine {
  busy: boolean
  described: boolean
}

/**
 * A folder: its row, then, while open, its listing (or the line that stands
 * for it). The row is the same element open or closed, so it keeps focus.
 */
function FolderRow({ entry, depth, ...props }: RowProps) {
  const open = props.expanded.has(entry.path)
  const lineId = useId()
  const [line, setLine] = useState<FolderLine>({ busy: false, described: false })
  const shown = open ? line : { busy: false, described: false }
  return (
    <>
      <RowButton
        entry={entry}
        depth={depth}
        busy={shown.busy}
        describedBy={shown.described ? lineId : undefined}
        {...props}
      />
      {open ? (
        <Branch path={entry.path} depth={depth + 1} lineId={lineId} onLine={setLine} {...props} />
      ) : null}
    </>
  )
}

function Branch({
  path,
  depth,
  lineId,
  onLine,
  ...props
}: TreeProps & {
  path: string
  depth: number
  lineId: string
  onLine(line: FolderLine): void
}) {
  const folder = useFolderEntries(props.agentId, path, props.query, props.expanded)
  const { listing } = folder
  const busy = listing.isPending
  const described = folderHasLine(listing, folder.entries, props.query)
  useLayoutEffect(() => onLine({ busy, described }), [onLine, busy, described])
  if (listing.isPending) return <FolderLoading depth={depth} id={lineId} />
  if (listing.isError) return <FolderFailure listing={listing} depth={depth} id={lineId} />
  return (
    <TreeLevel
      listing={listing.data}
      entries={folder.entries}
      depth={depth}
      lineId={lineId}
      {...props}
    />
  )
}

function RowButton({
  entry,
  depth,
  busy = false,
  describedBy,
  ...props
}: RowProps & { busy?: boolean; describedBy?: string }) {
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
      aria-busy={busy || undefined}
      aria-description={blocked ? t(blocked) : undefined}
      aria-describedby={describedBy}
      // The name is the row's text already: a title that repeats it is read
      // twice. It says something only for a blocked row (why) or a name the
      // row cuts short (the whole name, set when the pointer arrives).
      title={blocked ? t(blocked) : undefined}
      onPointerEnter={
        blocked
          ? undefined
          : (event) => {
              const row = event.currentTarget
              const name = row.querySelector<HTMLElement>('.files-row__name')
              if (name && name.scrollWidth > name.clientWidth) row.title = entry.name
              else row.removeAttribute('title')
            }
      }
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
  )
}

/** A folder's listing on its way: a quiet line under it, after the wait delay. */
function FolderLoading({ depth, id }: { depth: number; id: string }) {
  const shown = useDelayed()
  return (
    <p className="files-tree__hint" style={hintStyle(depth)} id={id} aria-hidden="true">
      {shown ? (
        <>
          <LoaderCircle className="files-spin" size={12} strokeWidth={2} aria-hidden />
          {t('files.loading')}
        </>
      ) : null}
    </p>
  )
}

/**
 * A listing that failed. At the top level it stands outside the tree as an
 * alert; under a folder it is that folder's line (described, said through
 * the tree's alert region), and its Try again is for the pointer: the
 * keyboard's way is Refresh, which reads every open folder again.
 */
function FolderFailure({
  listing,
  depth,
  id,
}: {
  listing: { error: unknown; refetch(): unknown }
  depth: number
  id?: string
}) {
  const kind = failureKind(listing.error)
  // A refusal (hidden, unsafe) will not change on a retry; a fault might.
  const refused = kind === 'denied' || kind === 'unsafe'
  const text = refused ? t('files.folder.denied') : t('files.folder.failed')
  const nested = depth > 0
  const retry = refused ? null : (
    <LinkButton onClick={() => void listing.refetch()} tabIndex={nested ? -1 : undefined}>
      {t('files.retry')}
    </LinkButton>
  )
  if (!nested) {
    return (
      <p className="files-tree__hint" style={hintStyle(depth)} role="alert" data-tone="danger">
        {text}
        {retry}
      </p>
    )
  }
  return (
    <p className="files-tree__hint" style={hintStyle(depth)} aria-hidden="true" data-tone="danger">
      <span id={id}>{text}</span>
      {retry}
      <Said alert>{text}</Said>
    </p>
  )
}
