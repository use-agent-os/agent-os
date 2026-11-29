import { useQueryClient, type QueryClient, type UseQueryResult } from '@tanstack/react-query'
import { useRpc } from '@/app/providers'
import { useCallback, useEffect, useMemo, useRef } from 'react'
import { create } from 'zustand'
import {
  ancestors,
  baseName,
  failureKind,
  filterEntries,
  parentPath,
  ticketUsable,
  type FailureKind,
  type FileEntry,
  type FileKind,
  type Listing,
  type ReadResult,
  type TicketResult,
} from './workspace-files'
import {
  invalidateWorkspace,
  listingKey,
  mintTicket,
  readKey,
  ticketKey,
  useFileText,
  useFileTicket,
  useListing,
} from './workspace-files-queries'

// The controller of a workspace file browser: what it shows (open folders,
// selected file, filter, which pane is in front), how a path from elsewhere
// (a tool row, a Markdown link, a breadcrumb) is revealed, which entries a
// folder shows under the filter, and whether a file is read as text or
// fetched by ticket. No UI and no copy: each console renders it its own way.

/* ── View state ─────────────────────────────────────────────────────────── */

// Kept outside the component so hiding the panel, switching tabs or changing
// the layout does not lose the place; it lasts for the life of the page.

/** Which pane a one-pane view shows: the tree, or the selected file. */
export type FilesMode = 'tree' | 'file'

export interface FilesView {
  /** Open folders, workspace-relative. */
  expanded: readonly string[]
  /** The selected file (or folder, from a reveal), or null. */
  selected: string | null
  /** The name filter as typed. */
  query: string
  mode: FilesMode
}

export const EMPTY_VIEW: FilesView = { expanded: [], selected: null, query: '', mode: 'tree' }

type ViewPatch = Partial<FilesView> | ((view: FilesView) => Partial<FilesView>)

interface FilesState {
  views: Record<string, FilesView>
  update(key: string, patch: ViewPatch): void
}

export const useFilesStore = create<FilesState>((set) => ({
  views: {},
  update(key, patch) {
    set((state) => {
      const view = state.views[key] ?? EMPTY_VIEW
      const next = typeof patch === 'function' ? patch(view) : patch
      return { views: { ...state.views, [key]: { ...view, ...next } } }
    })
  },
}))

export function resetFilesForTests(): void {
  useFilesStore.setState({ views: {} })
}

/** The store key of one view: a session's view of one agent's workspace. */
export function filesViewKey(sessionKey: string | null, agentId: string): string {
  return `${sessionKey ?? ''}\u0000${agentId}`
}

/* ── Pure transitions ───────────────────────────────────────────────────── */

/** Open a folder, or close it together with every folder opened beneath it. */
export function toggleFolder(view: FilesView, path: string): Partial<FilesView> {
  return {
    expanded: view.expanded.includes(path)
      ? view.expanded.filter((p) => p !== path && !p.startsWith(`${path}/`))
      : [...view.expanded, path],
  }
}

/**
 * Show a path: its ancestors open and the filter cleared. A folder (or the
 * root, `''`) opens in the tree beside whatever file is showing; a file is
 * selected and brought to the front.
 */
export function showPathPatch(
  view: FilesView,
  path: string,
  kind?: 'directory' | 'file',
): Partial<FilesView> {
  const open = new Set([...view.expanded, ...ancestors(path)])
  if (kind === 'directory' && path) open.add(path)
  return {
    expanded: [...open],
    query: '',
    ...(kind === 'directory' || !path
      ? { mode: 'tree' as const }
      : { mode: 'file' as const, selected: path }),
  }
}

/**
 * Whether an open folder holds a match for the filter in what has been
 * loaded of it. A folder whose contents are not loaded yet keeps showing,
 * as does one whose listing failed (a retry may find a match); one the
 * gateway refused (hidden, unsafe) never lists anything, so it holds none.
 * The latest answer decides: a folder refused since it was listed holds
 * none either, whatever its old listing (still cached) held.
 * `needle` is the trimmed, lower-cased filter.
 */
export function holdsMatch(
  client: QueryClient,
  agentId: string,
  path: string,
  needle: string,
  expanded: ReadonlySet<string>,
  depth = 0,
): boolean {
  const state = client.getQueryState<Listing>(listingKey(agentId, path))
  if (state?.status === 'error') {
    const kind = failureKind(state.error)
    if (kind === 'denied' || kind === 'unsafe') return false
  }
  const listing = state?.data
  if (!listing) return true
  if (depth > 16) return true
  return listing.entries.some(
    (entry) =>
      entry.name.toLowerCase().includes(needle) ||
      (entry.type === 'directory' &&
        expanded.has(entry.path) &&
        holdsMatch(client, agentId, entry.path, needle, expanded, depth + 1)),
  )
}

/**
 * The entries of one folder to show under the filter: a name that matches,
 * or an open folder that holds a match (or is not loaded yet).
 */
export function visibleEntries(
  client: QueryClient,
  agentId: string,
  entries: readonly FileEntry[],
  query: string,
  expanded: ReadonlySet<string>,
): FileEntry[] {
  const needle = query.trim().toLowerCase()
  return filterEntries(entries, query, expanded).filter(
    (entry) =>
      !needle ||
      entry.name.toLowerCase().includes(needle) ||
      holdsMatch(client, agentId, entry.path, needle, expanded),
  )
}

/** At this width and up the tree and the file sit side by side. */
export const SPLIT_MIN_WIDTH = 640

/** Which panes to draw: both when split, else the file when it is in front, else the tree. */
export function filesPanes(options: { split: boolean; mode: FilesMode; selectedIsFile: boolean }): {
  showTree: boolean
  showViewer: boolean
} {
  const showViewer = options.selectedIsFile && (options.split || options.mode === 'file')
  return { showTree: options.split || !showViewer, showViewer }
}

/* ── The view hook ──────────────────────────────────────────────────────── */

/** A one-shot request to show a path; a new `nonce` asks again. */
export interface FilesReveal {
  path: string
  nonce: number
}

/**
 * Requests already turned into a view change, by identity. A view mounted
 * again (another session and back, the gateway away and back) must not
 * replay a request over what the user did since.
 */
const handledReveals = new WeakSet<FilesReveal>()

/** Whether a view has already shown this request. */
export function revealHandled(reveal: FilesReveal): boolean {
  return handledReveals.has(reveal)
}

/** What the root listing says, in the order a view checks it. */
export type FilesRootPhase =
  /** The first listing is loading. */
  | 'loading'
  /** The gateway has no file browser (METHOD_NOT_FOUND): nothing to retry. */
  | 'outdated'
  /** The listing failed; `rootFailure` says how, Retry may help. */
  | 'error'
  /** The workspace folder does not exist yet (the agent never wrote a file). */
  | 'missing'
  /** The workspace exists and is empty. */
  | 'empty'
  /** The tree has entries. */
  | 'ready'

export interface FilesViewController {
  /** The stored view: open folders, selected path, filter text, pane in front. */
  view: FilesView
  /** `view.expanded` as a set, for lookups while rendering rows. */
  expanded: ReadonlySet<string>
  /** The root listing query (`isFetching` drives a Refresh spinner, `refetch` a Retry). */
  root: UseQueryResult<Listing>
  rootPhase: FilesRootPhase
  /** The failure kind behind `outdated` / `error`, else null. Each console words it. */
  rootFailure: FailureKind | null
  /**
   * The filter is set, no root entry matches it and no folder is open: the
   * tree would show nothing, so say there are no matches.
   */
  noMatches: boolean
  /** The selected path's entry as its folder listed it, when that listing is cached. */
  selectedEntry: FileEntry | undefined
  /** A path is selected and it is not known to be a folder: there is a file to preview. */
  selectedIsFile: boolean
  /**
   * A reveal is on its way (its folder is being listed) and may replace the
   * selected file, so a view need not draw (and read) the one it replaces.
   * False for a reveal that will not: the file already selected, the root,
   * or a path its folder's listing already names a folder.
   */
  revealPending: boolean
  /** Open a folder, or close it and every folder beneath it. */
  toggle(path: string): void
  /** Select a file and bring it to the front. */
  openFile(entry: Pick<FileEntry, 'path'>): void
  /** Show a folder in the tree, or open a file, by path (ancestors opened, filter cleared). */
  showPath(path: string, kind?: 'directory' | 'file'): void
  setQuery(query: string): void
  /** Bring the tree to the front (a one-pane view's Back). */
  showTree(): void
  /** Refetch everything cached for this agent's workspace. */
  refresh(): void
}

export interface FilesViewOptions {
  /**
   * A folder was shown on request (`showPath(path, 'directory')`: a
   * breadcrumb, a reveal). The view scrolls its row into view and focuses
   * it. Read live.
   */
  onFolderShown?: (path: string) => void
}

/**
 * One file browser's controller. `viewKey` names the stored view
 * (`filesViewKey(sessionKey, agentId)`), `agentId` the workspace, and
 * `reveal` a path to show next: its folder's listing says whether it is a
 * folder to open or a file to show, and each `nonce` is handled once.
 */
export function useFilesView(
  viewKey: string,
  agentId: string,
  reveal: FilesReveal | null,
  options: FilesViewOptions = {},
): FilesViewController {
  const view = useFilesStore((s) => s.views[viewKey]) ?? EMPTY_VIEW
  const update = useFilesStore((s) => s.update)
  const setView = useCallback((patch: ViewPatch) => update(viewKey, patch), [viewKey, update])
  const queryClient = useQueryClient()
  const root = useListing(agentId, '')
  const expanded = useMemo(() => new Set(view.expanded), [view.expanded])
  const onFolderShown = useRef(options.onFolderShown)
  useEffect(() => {
    onFolderShown.current = options.onFolderShown
  }, [options.onFolderShown])

  const toggle = useCallback((path: string) => setView((v) => toggleFolder(v, path)), [setView])
  const openFile = useCallback(
    (entry: Pick<FileEntry, 'path'>) => setView({ selected: entry.path, mode: 'file' }),
    [setView],
  )
  const showPath = useCallback(
    (path: string, kind?: 'directory' | 'file') => {
      setView((v) => showPathPatch(v, path, kind))
      if (kind === 'directory' && path) onFolderShown.current?.(path)
    },
    [setView],
  )
  const setQuery = useCallback((query: string) => setView({ query }), [setView])
  const showTree = useCallback(() => setView({ mode: 'tree' }), [setView])
  const refresh = useCallback(
    () => void invalidateWorkspace(queryClient, agentId),
    [queryClient, agentId],
  )

  // A path from the transcript (or a Markdown link): its folder's listing
  // says whether it is a folder to open or a file to show.
  const revealParent = reveal ? parentPath(reveal.path) : ''
  const parentListing = useListing(agentId, revealParent, reveal !== null)
  // Once per nonce within a view (a caller may hand the same request in a new
  // object), and once per request object across mounts.
  const handled = useRef<{ viewKey: string; nonce: number } | null>(null)
  useEffect(() => {
    if (!reveal || handledReveals.has(reveal)) return
    if (handled.current?.viewKey === viewKey && handled.current.nonce === reveal.nonce) {
      // The same request in a new object: answered already.
      handledReveals.add(reveal)
      return
    }
    const done = () => {
      handled.current = { viewKey, nonce: reveal.nonce }
      handledReveals.add(reveal)
    }
    if (reveal.path === '') {
      done()
      showPath('', 'directory')
      return
    }
    if (parentListing.isPending) return
    done()
    const name = baseName(reveal.path)
    const entry = parentListing.data?.entries.find((e) => e.name === name)
    showPath(reveal.path, entry?.type === 'directory' ? 'directory' : 'file')
  }, [reveal, viewKey, parentListing.isPending, parentListing.data, showPath])

  const selectedEntry = useMemo(() => {
    if (!view.selected) return undefined
    const listing = queryClient.getQueryData<{ entries: FileEntry[] }>(
      listingKey(agentId, parentPath(view.selected)),
    )
    return listing?.entries.find((e) => e.path === view.selected)
  }, [queryClient, agentId, view.selected])
  const selectedIsFile = view.selected !== null && selectedEntry?.type !== 'directory'

  let rootPhase: FilesRootPhase
  let rootFailure: FailureKind | null = null
  if (root.isPending) rootPhase = 'loading'
  else if (root.isError) {
    rootFailure = failureKind(root.error)
    rootPhase = rootFailure === 'outdated' ? 'outdated' : 'error'
  } else if (!root.data.exists) rootPhase = 'missing'
  else if (root.data.entries.length === 0) rootPhase = 'empty'
  else rootPhase = 'ready'

  const needle = view.query.trim().toLowerCase()
  const noMatches =
    rootPhase === 'ready' &&
    needle !== '' &&
    !(root.data?.entries ?? []).some((e) => e.name.toLowerCase().includes(needle)) &&
    view.expanded.length === 0

  // A folder opens in the tree and leaves the selection as it is.
  const revealsFolder =
    reveal !== null &&
    (reveal.path === '' ||
      parentListing.data?.entries.find((e) => e.name === baseName(reveal.path))?.type ===
        'directory')
  const revealPending =
    reveal !== null &&
    !handledReveals.has(reveal) &&
    reveal.path !== view.selected &&
    !revealsFolder

  return {
    view,
    expanded,
    root,
    rootPhase,
    rootFailure,
    noMatches,
    selectedEntry,
    selectedIsFile,
    revealPending,
    toggle,
    openFile,
    showPath,
    setQuery,
    showTree,
    refresh,
  }
}

/* ── One folder of the tree ─────────────────────────────────────────────── */

export interface FolderEntries {
  /** The folder's listing query (`isPending`, `isError`, `refetch` for its own Retry). */
  listing: UseQueryResult<Listing>
  /** The entries to draw under the filter, in listing order; empty until loaded. */
  entries: FileEntry[]
}

/** One open folder: its listing (loaded when the folder is drawn) and what the filter leaves of it. */
export function useFolderEntries(
  agentId: string,
  path: string,
  query: string,
  expanded: ReadonlySet<string>,
): FolderEntries {
  const listing = useListing(agentId, path)
  const client = useQueryClient()
  const entries = listing.data
    ? visibleEntries(client, agentId, listing.data.entries, query, expanded)
    : []
  return { listing, entries }
}

/* ── One file ───────────────────────────────────────────────────────────── */

/** File kinds shown from a download ticket (the bytes), never from a text read. */
export const TICKET_KINDS: ReadonlySet<FileKind> = new Set(['image', 'pdf'])

export interface FilePreview {
  /** The text read (`workspace.files.read`); idle when the file is shown by ticket. */
  read: UseQueryResult<ReadResult>
  /** The download ticket (`workspace.files.download`); idle unless `byTicket`. */
  ticket: UseQueryResult<TicketResult>
  /**
   * The file is shown from a ticket URL (an image, a PDF). Known up front
   * from the listed kind, which saves a text read; otherwise decided by what
   * the read reports.
   */
  byTicket: boolean
  /** The listed kind, else the read's, else `other`. */
  kind: FileKind
  /** The text read's result, once there is one. */
  result: ReadResult | undefined
  size: number | undefined
  mtimeMs: number | undefined
  /** The whole text when it was read complete (not cut): what Download saves from memory. */
  completeText: string | null
  /** Lines in a complete, non-empty text; 0 when cut (the count would be short) or empty. */
  lineCount: number
  /** The rejection that decides the preview (the ticket's when `byTicket`, else the read's). */
  failure: Error | null
  /** A read or a ticket is being fetched. */
  refreshing: boolean
  /** Read this file again (text and ticket). */
  refresh(): void
  /**
   * The ticket a download started now uses: the current download ticket
   * while it has time left and no download failed on it, else a new one,
   * which becomes the current one. The current download ticket is the
   * newest ticket for this file: the one on screen, or the last one a
   * download asked for, whichever arrived later. A ticket a download asked
   * for is not put in the preview's cache: what is on screen (a drawn PDF)
   * stays as it is.
   */
  downloadTicket(): Promise<TicketResult>
  /** A download on this ticket failed: it is dead, and never handed out again. */
  ticketFailed(ticket: TicketResult): void
}

/** One file's preview: the read-or-ticket decision and the queries behind it. */
export function useFilePreview(agentId: string, path: string, entry?: FileEntry): FilePreview {
  const queryClient = useQueryClient()
  const rpc = useRpc()
  const knownKind = entry?.kind
  const ticketFirst = knownKind !== undefined && TICKET_KINDS.has(knownKind)
  const read = useFileText(agentId, path, !ticketFirst)
  const readKind = read.data?.kind
  const byTicket = ticketFirst || (readKind !== undefined && TICKET_KINDS.has(readKind))
  const ticket = useFileTicket(agentId, path, byTicket)

  const result = read.data
  const kind: FileKind = knownKind ?? result?.kind ?? 'other'
  const completeText = result?.previewable && !result.truncated ? result.content : null
  const lineCount =
    result?.previewable && !result.truncated && result.content
      ? result.content.split('\n').length - (result.content.endsWith('\n') ? 1 : 0)
      : 0
  const failure = byTicket
    ? ticket.isError
      ? ticket.error
      : null
    : read.isError
      ? read.error
      : null

  const refresh = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: readKey(agentId, path) })
    void queryClient.invalidateQueries({ queryKey: ticketKey(agentId, path) })
  }, [queryClient, agentId, path])

  // Download tickets (see `downloadTicket`): the last one minted for a
  // download, and the URLs of those a download failed on. A ticket can die
  // before its time (its connection gone, the gateway restarted), so one
  // that failed is never tried again, even while it looks good.
  //
  // "Newest" is by order of arrival, counted here, not by clock: two tickets
  // can arrive in the same millisecond, and a tie on the clock would pick the
  // wrong one.
  const ticketData = ticket.data
  const ticketAt = ticket.dataUpdatedAt
  const arrivals = useRef(0)
  const shown = useRef<{ ticket: TicketResult; at: number; order: number } | null>(null)
  const minted = useRef<{ ticket: TicketResult; at: number; order: number } | null>(null)
  const failed = useRef(new Set<string>())
  useEffect(() => {
    arrivals.current += 1
    shown.current = ticketData
      ? { ticket: ticketData, at: ticketAt, order: arrivals.current }
      : null
  }, [ticketData, ticketAt])
  const downloadTicket = useCallback(async () => {
    const onScreen = shown.current
    const own = minted.current
    const current = own && (!onScreen || own.order > onScreen.order) ? own : onScreen
    if (
      current &&
      !failed.current.has(current.ticket.url) &&
      ticketUsable(current.ticket, current.at, Date.now())
    ) {
      return current.ticket
    }
    const fresh = await mintTicket(rpc, agentId, path)
    arrivals.current += 1
    minted.current = { ticket: fresh, at: Date.now(), order: arrivals.current }
    return fresh
  }, [rpc, agentId, path])
  const ticketFailed = useCallback((dead: TicketResult) => {
    failed.current.add(dead.url)
  }, [])

  return {
    read,
    ticket,
    byTicket,
    kind,
    result,
    size: result?.size ?? entry?.size ?? ticket.data?.size,
    mtimeMs: result?.mtimeMs ?? entry?.mtimeMs,
    completeText,
    lineCount,
    failure,
    refreshing: read.isFetching || ticket.isFetching,
    refresh,
    downloadTicket,
    ticketFailed,
  }
}
