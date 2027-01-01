import {
  ChevronRight,
  GripVertical,
  MessagesSquare,
  MoreHorizontal,
  Search,
  SearchX,
  Trash2,
  X,
} from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type DragEvent,
  type KeyboardEvent,
  type MouseEvent,
  type ReactNode,
} from 'react'
import { Link, useHref, useLocation, useNavigate } from 'react-router'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webCommon'
import '@/i18n/en/webShell'
import { usePendingQuestions } from '@/lib/pending-questions'
import { sessionParent, sessionRowLabel } from '@/lib/session-panel/session-rows'
import {
  filterSessionTree,
  indexSessionTree,
  LISTED_SESSION_ACCESS,
  nestSessions,
  sessionAncestors,
} from '@/lib/session-tree'
import { useNeedsYouSessions } from '@/lib/needs-you'
import { cn } from '@/lib/utils'
import { StatusGlyph, activityStateLabel } from '@/views/activity/StatusGlyph'
import { parseSingleDeleteResult, relTimeLabel, type DeleteResult } from '@/views/sessions/logic'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/web/components/ui/alert-dialog'
import { ResetSessionDialog } from './ResetSessionDialog'
import { Button } from '@/web/components/ui/button'
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from '@/web/components/ui/context-menu'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/web/components/ui/dropdown-menu'
import { Input } from '@/web/components/ui/input'
import { EmptyState, ErrorState, LoadingRegion, Skeleton } from '@/web/components/ui/states'
import { Row, Rows } from '@/web/motion/Rows'
import { AgentFilter } from './AgentFilter'
import { ChannelIcon } from './channel-icon'
import { exportSessionMarkdown } from './session-actions'
import { SESSIONS_QUERY_KEY, useSessionsList, type SessionsListData } from './session-data'
import {
  NO_FILTERS,
  PINS_KEY,
  groupSessions,
  hasActiveFilters,
  matchesFilters,
  movePin,
  orderPins,
  parsePins,
  reorderPins,
  sessionAgent,
  sessionChannel,
  sessionIsRunning,
  keyLabel,
  sessionTitle,
  PINS_ADOPTED_KEY,
  sessionPinned,
  type SessionFilters,
  type SessionNode,
  type SessionRow,
  type SessionSection,
} from './session-list'
import { usePhonePage } from './phone-page'
import { pathToSessionKey, sessionKeyToPath } from './session-url'
import { useShell } from './shell-store'

// A subagent row's avatar and status come with the avatar generator: loaded
// when the first such row is drawn (as a rule, when a parent opens), not with
// the console.
const childMark = () => import('./SessionChildMark')
const ChildAvatar = lazy(() => childMark().then((m) => ({ default: m.ChildAvatar })))
const ChildStatus = lazy(() => childMark().then((m) => ({ default: m.ChildStatus })))

// ── Row titles ──────────────────────────────────────────────────────────────

/**
 * The gateway's fallback "derived title" for an unnamed session is the short
 * opaque session id (8 hex characters): an identifier, not a title.
 */
function isOpaqueTitle(title: string): boolean {
  return /^[0-9a-f]{8}$/i.test(title.trim())
}

/**
 * How a list row names a session. A real name or derived title is the
 * headline; an unnamed session reads as untitled (the caller shows "New
 * conversation", as the chat header does) with its short id as a secondary
 * identifier, never the id as the headline.
 */
export function sessionHeadline(row: SessionRow): { title: string | null; id: string } {
  const display = String(row.display_name || row.displayName || '').trim()
  const derived = String(row.derived_title || row.derivedTitle || '').trim()
  const key = keyLabel(row.key)
  if (display) return { title: display, id: key }
  if (derived && !isOpaqueTitle(derived) && derived !== key) return { title: derived, id: key }
  return { title: null, id: derived && isOpaqueTitle(derived) ? derived : key }
}

// ── Browser-stored list preferences ─────────────────────────────────────────

function readPins(): string[] {
  try {
    return parsePins(localStorage.getItem(PINS_KEY))
  } catch {
    return []
  }
}

function store(key: string, value: string): void {
  try {
    localStorage.setItem(key, value)
  } catch {
    /* storage unavailable: the choice applies to this tab */
  }
}

/** The order this browser arranged the pinned sessions in (not which are pinned). */
export function usePins(): [string[], (next: string[]) => void] {
  const [pins, setPinsState] = useState<string[]>(readPins)
  const setPins = useCallback((next: string[]) => {
    setPinsState(next)
    store(PINS_KEY, JSON.stringify(next))
  }, [])
  return [pins, setPins]
}

function pinsAdopted(): boolean {
  try {
    return localStorage.getItem(PINS_ADOPTED_KEY) === '1'
  } catch {
    return true
  }
}

/**
 * Pins used to live in this browser only. Hand the ones still stored here to
 * the gateway once, so an upgrade does not empty the Pinned section; after
 * that the stored list is only an order. A pin the gateway refuses leaves the
 * flag unset, and the next load tries again.
 */
function useAdoptLocalPins(rows: readonly SessionRow[], ready: boolean, order: readonly string[]) {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const started = useRef(false)
  useEffect(() => {
    if (!ready || started.current || pinsAdopted()) return
    started.current = true
    const known = new Map(rows.map((row) => [row.key, row]))
    const pending = order.filter((key) => {
      const row = known.get(key)
      return row !== undefined && !row.provisional && !sessionPinned(row)
    })
    void (async () => {
      const results = await Promise.allSettled(
        pending.map((key) => rpc.call('sessions.pin', { key, pinned: true })),
      )
      if (results.every((r) => r.status === 'fulfilled')) store(PINS_ADOPTED_KEY, '1')
      if (pending.length > 0) {
        await queryClient.invalidateQueries({ queryKey: SESSIONS_QUERY_KEY })
      }
    })()
  }, [rpc, queryClient, rows, ready, order])
}

function sectionTitle(section: SessionSection): string {
  switch (section.id) {
    case 'pinned':
      return t('webShell.sectionPinned')
    case 'today':
      return t('webShell.sectionToday')
    case 'yesterday':
      return t('webShell.sectionYesterday')
    case 'previous7':
      return t('webShell.sectionPrevious7')
    case 'older':
      return t('webShell.sectionOlder')
  }
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

// ── The list ────────────────────────────────────────────────────────────────

// Rows rise in once, on the first load of this page only: re-opening the list
// shows it as it is.
let listEntered = false

/** Whether this mount should stagger its first rows in. */
function useFirstLoadStagger(ready: boolean): boolean {
  const [stagger, setStagger] = useState(() => !listEntered)
  useEffect(() => {
    if (!ready || !stagger) return
    listEntered = true
    // Past the longest entrance (300 ms + 5 steps of 30 ms); later rows just appear.
    const id = window.setTimeout(() => setStagger(false), 600)
    return () => window.clearTimeout(id)
  }, [ready, stagger])
  return stagger
}

function RowSkeleton({ wide }: { wide: boolean }) {
  return (
    <div className="flex items-center gap-2.5 px-2 py-1.5">
      <Skeleton className="size-6 shrink-0 rounded-full" />
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <Skeleton className={wide ? 'h-3 w-4/5' : 'h-3 w-3/5'} />
        <Skeleton className="h-2.5 w-1/3" />
      </div>
    </div>
  )
}

/** The list of sessions: in the pane beside the rail, or the phone's page above the bar. */
export function SessionList({ phone = false }: { phone?: boolean }) {
  const sessions = useSessionsList()
  const filters = useShell((s) => s.filters)
  const setFilters = useShell((s) => s.setFilters)
  const field = useRef<HTMLInputElement>(null)
  const [pinOrder, setPins] = usePins()
  const { pathname } = useLocation()
  const { onChoose } = usePhonePage()
  const currentKey = pathname.startsWith('/chat/') ? pathToSessionKey(pathname) : null

  const rows = sessions.rows
  useAdoptLocalPins(rows, sessions.isSuccess, pinOrder)
  const pins = useMemo(() => orderPins(rows, pinOrder), [rows, pinOrder])
  const active = hasActiveFilters(filters)
  const tree = useMemo(() => nestSessions(rows), [rows])
  // A match stays under its parent: the parent is kept to carry it, and opened.
  const sections = useMemo(() => {
    const shown = active
      ? filterSessionTree(tree, (row) => matchesFilters(row, filters), LISTED_SESSION_ACCESS)
      : tree
    return groupSessions(shown, { pins })
  }, [tree, active, filters, pins])
  // The open session's parents, so a child opened from anywhere shows in place.
  const openTo = useMemo(
    () =>
      currentKey
        ? sessionAncestors(indexSessionTree(tree, (row) => row.key).parentOf, currentKey)
        : [],
    [tree, currentKey],
  )

  // What was pressed is gone with its filter: a keyboard goes on in the field.
  const clear = (e: MouseEvent, patch: Partial<SessionFilters> = NO_FILTERS) => {
    setFilters(patch)
    if (e.detail === 0) field.current?.focus()
  }

  // What a parent closed by hand under a filter is closed for: that filter.
  const reveal = active ? JSON.stringify(filters) : null

  const firstLoad = useFirstLoadStagger(!sessions.isPending && sections.length > 0)
  // The phone's page comes in as a whole (PhonePages.tsx): not its rows once more.
  const stagger = firstLoad && !phone

  return (
    <div className="session-list">
      <div className="flex flex-col gap-2.5 px-3 pt-3 pb-2">
        <div className="flex h-7 items-center gap-0.5 pl-1">
          <h2 className="text-section">{t('webShell.sessionsHeading')}</h2>
          {rows.length > 0 ? (
            <span
              aria-hidden
              className="pane-count ml-2 rounded-full bg-surface-3 px-1.5 text-small leading-5 font-medium text-text-muted tabular-nums"
            >
              {rows.length}
            </span>
          ) : null}
          <Link
            to="/sessions"
            replace={phone}
            onClick={(e) => onChoose(e, '/sessions')}
            aria-label={t('webShell.sessionsAllLabel')}
            aria-current={pathname === '/sessions' ? 'page' : undefined}
            className="sessions-all target"
          >
            {t('webShell.sessionsAll')}
          </Link>
        </div>
        <div className="flex items-center gap-2">
          <label className="block min-w-0 flex-1">
            <span className="sr-only">{t('webShell.sessionsFilter')}</span>
            <Input
              ref={field}
              type="search"
              size="sm"
              icon={<Search />}
              value={filters.text}
              onChange={(e) => setFilters({ text: e.target.value })}
              placeholder={t('webShell.sessionsFilter')}
              className="session-filter touch:h-11"
            />
          </label>
          <AgentFilter field={field} />
        </div>
        {active ? <ActiveFilters filters={filters} onSet={clear} /> : null}
      </div>

      <div className="scroll-contained min-h-0 flex-1 px-2 pt-1">
        {sessions.isPending ? (
          <LoadingRegion className="pt-2">
            {Array.from({ length: 7 }, (_, i) => (
              <RowSkeleton key={i} wide={i % 3 !== 1} />
            ))}
          </LoadingRegion>
        ) : sessions.isError && rows.length === 0 ? (
          <ErrorState
            title={t('webShell.sessionsLoadFailed')}
            message={errorMessage(sessions.error)}
            onRetry={() => void sessions.refetch()}
          />
        ) : sections.length === 0 ? (
          active ? (
            <EmptyState
              size="sm"
              icon={<SearchX />}
              title={t('webShell.sessionsNoMatch')}
              description={<FilterSummary filters={filters} />}
              action={
                <Button size="sm" variant="outline" onClick={(e) => clear(e)}>
                  {t('webShell.sessionsClearFilters')}
                </Button>
              }
            />
          ) : (
            <EmptyState
              size="sm"
              icon={<MessagesSquare />}
              title={t('webShell.sessionsEmpty')}
              description={t('webShell.sessionsEmptyBody')}
            />
          )
        ) : (
          <Rows quiet={reveal}>
            {sections.map((section) => (
              <Row as="section" key={section.id} aria-label={sectionTitle(section)}>
                <h3 className="pane-group-label">{sectionTitle(section)}</h3>
                <ul
                  role="list"
                  className={stagger ? 'session-group anim-stagger' : 'session-group'}
                >
                  <Rows quiet={reveal}>
                    {section.nodes.map((node, index) => (
                      <SessionItem
                        key={node.row.key}
                        node={node}
                        depth={0}
                        currentKey={currentKey}
                        openTo={openTo}
                        reveal={reveal}
                        pins={pins}
                        setPins={setPins}
                        pinnedIndex={section.id === 'pinned' ? index : -1}
                        phone={phone}
                        onChoose={onChoose}
                      />
                    ))}
                  </Rows>
                </ul>
              </Row>
            ))}
          </Rows>
        )}
      </div>
    </div>
  )
}

function FilterSummary({ filters }: { filters: SessionFilters }) {
  return (
    <span>
      {filterChips(filters)
        .map((c) => c.label)
        .join(' · ')}
    </span>
  )
}

function filterChips(filters: SessionFilters) {
  const chips: { key: keyof SessionFilters; label: string }[] = []
  if (filters.text.trim())
    chips.push({
      key: 'text',
      label: t('webShell.sessionsFilterChipText', { value: filters.text.trim() }),
    })
  if (filters.agent)
    chips.push({
      key: 'agent',
      label: t('webShell.sessionsFilterChipAgent', { value: filters.agent }),
    })
  return chips
}

function ActiveFilters({
  filters,
  onSet,
}: {
  filters: SessionFilters
  onSet: (e: MouseEvent, patch?: Partial<SessionFilters>) => void
}) {
  return (
    <div
      role="group"
      aria-label={t('webShell.sessionsFilterActive')}
      className="flex flex-wrap items-center gap-1"
    >
      {filterChips(filters).map((chip) => (
        <button
          key={chip.key}
          type="button"
          onClick={(e) => onSet(e, { [chip.key]: NO_FILTERS[chip.key] })}
          className="press btn-soft target inline-flex max-w-full items-center gap-1 rounded-full px-2.5 text-small"
        >
          <span className="truncate">{chip.label}</span>
          <X className="size-3 shrink-0" aria-hidden />
        </button>
      ))}
      <Button size="sm" variant="link" onClick={(e) => onSet(e)} className="h-6 px-1">
        {t('webShell.sessionsClearFilters')}
      </Button>
    </div>
  )
}

// ── One row ─────────────────────────────────────────────────────────────────

interface ItemProps {
  node: SessionNode
  depth: number
  currentKey: string | null
  /** The open session's ancestors: each opens to show it. */
  openTo: readonly string[]
  /**
   * Set while a filter is on, and different for each filter: every parent
   * left in the list carries a match, and is open.
   */
  reveal: string | null
  pins: string[]
  setPins: (next: string[]) => void
  /** Index within the Pinned section, or -1. */
  pinnedIndex: number
  /** On the phone's page: opening a session closes it. */
  phone: boolean
  onChoose: ReturnType<typeof usePhonePage>['onChoose']
}

type ActionId = 'rename' | 'pin' | 'move-up' | 'move-down' | 'reset' | 'export' | 'copy' | 'delete'

/**
 * Open a console path in a new tab. Not `noopener`: a tab opened that way
 * starts with empty sessionStorage, so on a token gateway it would land on the
 * Connect screen. The opener link is cut right after instead, once the new
 * tab has its copy of this tab's sessionStorage.
 */
export function openInNewTab(url: string): void {
  const opened = window.open(url, '_blank')
  if (opened) opened.opener = null
}

function SessionItem(props: ItemProps) {
  const { node, depth, currentKey, openTo, reveal, pins, setPins, pinnedIndex } = props
  const row = node.row
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  // A subagent's row, wherever it is drawn (nested, or at the top level when
  // its parent is not loaded): its label, as the Session tab names it. That
  // is what the row is called in its menu, its dialogs and its rename field.
  const subagent = sessionParent(row) !== null
  const label = subagent ? sessionRowLabel(row) : null
  const title = label ?? sessionTitle(row)
  const running = sessionIsRunning(row)
  // A pending approval or question in this session: the shared "needs you" glyph.
  const needsYou = useNeedsYouSessions().has(row.key)
  const pinned = sessionPinned(row)
  // Collapsed until asked. Opened for the session on screen, once for each
  // session opened under this row: closing it by hand sticks until another
  // one is opened. While a filter is on, open unless closed by hand, and
  // closed for that filter only: the next one's matches are not hidden.
  const target = openTo.includes(row.key) ? currentKey : null
  const [opened, setOpened] = useState(target !== null)
  const [openedFor, setOpenedFor] = useState(target)
  const [shutFor, setShutFor] = useState<string | null>(null)
  if (target !== openedFor) {
    setOpenedFor(target)
    if (target !== null) {
      setOpened(true)
      setShutFor(null)
    }
  }
  const shut = reveal !== null && shutFor === reveal
  const expanded = reveal !== null ? !shut : opened
  const toggle = () => (reveal !== null ? setShutFor(shut ? null : reveal) : setOpened(!opened))
  const [renaming, setRenaming] = useState(false)
  const [renameValue, setRenameValue] = useState(title)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [confirmReset, setConfirmReset] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const actionsRef = useRef<HTMLButtonElement>(null)
  const href = sessionKeyToPath(row.key)
  // A new tab is a fresh document: it needs the full console path (router
  // basename included), not the router-relative one.
  const tabHref = useHref(href)

  const refresh = () => queryClient.invalidateQueries({ queryKey: SESSIONS_QUERY_KEY })

  const run = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try {
      await fn()
      await refresh()
      return true
    } catch (e) {
      setError(t('webShell.actionFailed', { action: label, message: errorMessage(e) }))
      return false
    } finally {
      setBusy(false)
    }
  }

  const submitRename = async () => {
    const name = renameValue.trim()
    // Saved as it was opened, the field holds what the row shows, which for
    // a subagent is its label and not its name: nothing to send.
    if (name === title.trim()) {
      setRenaming(false)
      setError(null)
      return
    }
    setBusy(true)
    setError(null)
    try {
      await rpc.call('sessions.rename', { key: row.key, name })
      queryClient.setQueryData<SessionsListData>(SESSIONS_QUERY_KEY, (prev) =>
        prev
          ? {
              ...prev,
              rows: prev.rows.map((r) =>
                r.key === row.key ? { ...r, display_name: name, displayName: name } : r,
              ),
            }
          : prev,
      )
      setRenaming(false)
      void refresh()
    } catch (e) {
      setError(t('webShell.renameFailed', { message: errorMessage(e) }))
    } finally {
      setBusy(false)
    }
  }

  // The row moves at once; the gateway stores the pin so every client (and
  // the agent) shares it. A refused call puts the row back with the refetch.
  const setPinned = async (on: boolean) => {
    setError(null)
    await queryClient.cancelQueries({ queryKey: SESSIONS_QUERY_KEY, exact: true })
    const at = on ? Date.now() : null
    queryClient.setQueryData<SessionsListData>(SESSIONS_QUERY_KEY, (prev) =>
      prev
        ? {
            ...prev,
            rows: prev.rows.map((r) =>
              r.key === row.key ? { ...r, pinned: on, pinned_at: at, pinnedAt: at } : r,
            ),
          }
        : prev,
    )
    const others = pins.filter((k) => k !== row.key)
    setPins(on ? [...others, row.key] : others)
    try {
      await rpc.call('sessions.pin', { key: row.key, pinned: on })
    } catch (e) {
      const action = on ? t('webShell.actionPin') : t('webShell.actionUnpin')
      setError(t('webShell.actionFailed', { action, message: errorMessage(e) }))
    }
    void refresh()
  }

  const onAction = (id: ActionId) => {
    switch (id) {
      case 'rename':
        setRenameValue(title)
        setRenaming(true)
        return
      case 'pin':
        void setPinned(!pinned)
        return
      case 'move-up':
        setPins(movePin(pins, row.key, -1))
        return
      case 'move-down':
        setPins(movePin(pins, row.key, 1))
        return
      case 'reset':
        setConfirmReset(true)
        return
      case 'export':
        void run(t('webShell.actionExport'), () => exportSessionMarkdown(rpc, row.key))
        return
      case 'copy':
        void navigator.clipboard
          ?.writeText(row.key)
          .then(() => toast.success(t('webShell.copiedKey')))
          .catch((e: unknown) =>
            setError(
              t('webShell.actionFailed', {
                action: t('webShell.actionCopyKey'),
                message: errorMessage(e),
              }),
            ),
          )
        return
      case 'delete':
        setConfirmDelete(true)
        return
    }
  }

  const confirmDeletion = async () => {
    setConfirmDelete(false)
    setBusy(true)
    setError(null)
    try {
      const res = await rpc.call<DeleteResult>('sessions.delete', { key: row.key })
      // A refused delete answers with errors instead of throwing; the row
      // and the total stay as they are, and the refetch reconciles.
      const outcome = parseSingleDeleteResult(res, row.key)
      if (!outcome.ok) {
        setError(t('webShell.deleteFailed', { message: outcome.reason }))
        void refresh()
        return
      }
      usePendingQuestions.getState().clearSession(row.key)
      if (pinned) setPins(pins.filter((k) => k !== row.key))
      queryClient.setQueryData<SessionsListData>(SESSIONS_QUERY_KEY, (prev) =>
        // Only a row still cached counts against the total: a refresh may
        // have removed it (and brought a total without it) already.
        prev?.rows.some((r) => r.key === row.key)
          ? {
              rows: prev.rows.filter((r) => r.key !== row.key),
              total: prev.total === null ? null : Math.max(0, prev.total - 1),
            }
          : prev,
      )
      if (currentKey === row.key) navigate('/chat')
      void refresh()
    } catch (e) {
      setError(t('webShell.deleteFailed', { message: errorMessage(e) }))
    } finally {
      setBusy(false)
    }
  }

  const onRowKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'F10' && e.shiftKey) {
      e.preventDefault()
      setMenuOpen(true)
    }
  }

  // Drag reordering inside the Pinned section.
  const dragProps =
    pinnedIndex >= 0
      ? {
          draggable: true,
          // As the event comes down: `onDragStart` of a `Row` is the library's own, for its type.
          onDragStartCapture: (e: DragEvent) => {
            e.dataTransfer.setData('text/x-agentos-pin', row.key)
            e.dataTransfer.effectAllowed = 'move'
          },
          onDragOver: (e: DragEvent) => {
            if (e.dataTransfer.types.includes('text/x-agentos-pin')) e.preventDefault()
          },
          onDrop: (e: DragEvent) => {
            const fromKey = e.dataTransfer.getData('text/x-agentos-pin')
            const from = pins.indexOf(fromKey)
            if (from < 0 || fromKey === row.key) return
            e.preventDefault()
            setPins(reorderPins(pins, from, pins.indexOf(row.key)))
          },
        }
      : {}

  const menuItems = (
    Item: typeof DropdownMenuItem | typeof ContextMenuItem,
    Sep: () => ReactNode,
  ) => (
    <>
      <Item onSelect={() => openInNewTab(tabHref)}>{t('webShell.actionOpenNewTab')}</Item>
      <Item onSelect={() => onAction('rename')}>{t('webShell.actionRename')}</Item>
      <Item onSelect={() => onAction('pin')}>
        {pinned ? t('webShell.actionUnpin') : t('webShell.actionPin')}
      </Item>
      {pinned ? (
        <>
          <Item onSelect={() => onAction('move-up')}>{t('webShell.actionMoveUp')}</Item>
          <Item onSelect={() => onAction('move-down')}>{t('webShell.actionMoveDown')}</Item>
        </>
      ) : null}
      {Sep()}
      <Item onSelect={() => onAction('reset')}>{t('webShell.actionReset')}</Item>
      <Item onSelect={() => onAction('export')}>{t('webShell.actionExport')}</Item>
      <Item onSelect={() => onAction('copy')}>{t('webShell.actionCopyKey')}</Item>
      {Sep()}
      <Item variant="danger" onSelect={() => onAction('delete')}>
        {t('webShell.actionDelete')}
      </Item>
    </>
  )

  const current = currentKey === row.key
  // An unnamed session reads "New conversation" with its short id beside the
  // agent, as the chat header does; the id is never the headline.
  const headline = label ? { title: label, id: keyLabel(row.key) } : sessionHeadline(row)
  const channel = sessionChannel(row)
  const agent = sessionAgent(row)
  const tile = (
    <span
      className={cn(
        'session-tile relative grid size-7 shrink-0 place-items-center',
        current && 'session-tile-current',
      )}
    >
      <ChannelIcon channel={channel} className="flex" />
      {running ? (
        <span
          role="img"
          aria-label={t('webShell.sessionRunning')}
          className="absolute top-0 right-0 flex"
        >
          <StatusGlyph state="working" size={8} data-live data-status-icon />
        </span>
      ) : null}
    </span>
  )
  return (
    <Row data-session-key={row.key} {...dragProps}>
      <ContextMenu>
        <ContextMenuTrigger asChild>
          <div
            data-current={current || undefined}
            className="session-row group relative flex items-center transition-colors duration-[var(--duration-fast)]"
            style={depth ? { paddingLeft: depth * 20 } : undefined}
            onKeyDown={onRowKeyDown}
          >
            {pinnedIndex >= 0 ? (
              <GripVertical
                className="-mr-1 ml-0.5 size-3.5 shrink-0 cursor-grab text-text-muted opacity-60 group-hover:opacity-100"
                aria-hidden
              />
            ) : null}
            {/* The disclosure gutter: every row keeps it, with or without
                children, so tiles and titles line up in one column. */}
            <span data-disclosure className="flex w-4 shrink-0 justify-center">
              {node.children.length > 0 ? (
                <button
                  type="button"
                  onClick={toggle}
                  aria-expanded={expanded}
                  aria-label={
                    expanded ? t('webShell.sessionCollapse') : t('webShell.sessionExpand')
                  }
                  className="target inline-flex items-center justify-center rounded-full text-text-muted hover:text-text"
                >
                  <ChevronRight
                    className={cn(
                      'size-3.5 transition-transform duration-[var(--duration-base)] ease-[var(--ease-out)]',
                      expanded && 'rotate-90',
                    )}
                    aria-hidden
                  />
                </button>
              ) : null}
            </span>
            {renaming ? (
              <form
                className="flex min-w-0 flex-1 items-center gap-1 px-1.5 py-1.5"
                onSubmit={(e) => {
                  e.preventDefault()
                  void submitRename()
                }}
              >
                <input
                  autoFocus
                  aria-label={t('webShell.renameLabel')}
                  value={renameValue}
                  onChange={(e) => setRenameValue(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Escape') {
                      e.stopPropagation()
                      setRenaming(false)
                      setError(null)
                    }
                  }}
                  disabled={busy}
                  aria-invalid={error ? true : undefined}
                  aria-describedby={error ? `${row.key}-error` : undefined}
                  className="session-rename h-8 min-w-0 flex-1 rounded-md border border-border-control bg-surface-inset px-2 text-ui"
                />
                <Button size="sm" variant="primary" type="submit" disabled={busy}>
                  {t('webShell.renameSave')}
                </Button>
              </form>
            ) : (
              <Link
                to={href}
                replace={props.phone}
                onClick={(e) => {
                  if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return
                  // Protect this row while React loads the destination. An
                  // outstanding history check can finish before it renders.
                  useShell.setState({ openSession: row.key })
                  props.onChoose(e, href)
                }}
                aria-current={current ? 'page' : undefined}
                title={label ?? undefined}
                className="target flex min-w-0 flex-1 items-center gap-2.5 py-[7px] pr-2.5 pl-1 text-ui"
              >
                {subagent ? (
                  <Suspense fallback={tile}>
                    <ChildAvatar row={row} />
                  </Suspense>
                ) : (
                  tile
                )}
                <span className="flex min-w-0 flex-1 flex-col gap-px">
                  <span className="session-line flex min-w-0 items-baseline gap-2">
                    {needsYou ? (
                      <StatusGlyph
                        state="needs_you"
                        className="self-center"
                        label={activityStateLabel('needs_you')}
                        title={activityStateLabel('needs_you')}
                        data-needs-you
                      />
                    ) : null}
                    <span
                      className={cn(
                        'session-title min-w-0 flex-1 truncate',
                        headline.title === null && 'text-text-muted',
                        current && 'font-medium',
                      )}
                    >
                      {headline.title ?? t('webShell.sessionUntitled')}
                    </span>
                  </span>
                  <span className="flex min-w-0 items-center gap-1.5 text-small leading-4 text-text-muted">
                    <span className="min-w-0 truncate">
                      {headline.title === null ? (
                        <span className="font-mono text-[0.71875rem] tracking-tight">
                          {headline.id}
                          <span aria-hidden>{' · '}</span>
                        </span>
                      ) : null}
                      {subagent ? (
                        <Suspense>
                          <ChildStatus row={row} />
                        </Suspense>
                      ) : null}
                      {agent}
                      <span className="sr-only">
                        {' · '}
                        {channel}
                      </span>
                    </span>
                    {row.provisional ? (
                      <span className="shrink-0 text-accent">
                        {t('webShell.sessionProvisional')}
                      </span>
                    ) : null}
                    {!expanded && node.childCount > 0 ? (
                      <span
                        className="session-children inline-flex shrink-0 items-center gap-1 rounded-full bg-surface-3 px-1.5 leading-4 tabular-nums"
                        title={tPlural('webShell.sessionChildren', node.childCount)}
                      >
                        <span className="sr-only">
                          {tPlural('webShell.sessionChildren', node.childCount)}
                          {node.childRunning ? `, ${t('webShell.sessionChildrenRunning')}` : ''}
                        </span>
                        <span aria-hidden>{node.childCount}</span>
                        {node.childRunning ? (
                          <span aria-hidden className="status-dot size-1.5 text-accent" />
                        ) : null}
                      </span>
                    ) : null}
                    <span className="ml-auto shrink-0 pl-1 tabular-nums">
                      {relTimeLabel(row.updated_at ?? row.updatedAt ?? '')}
                    </span>
                  </span>
                </span>
              </Link>
            )}
            {!renaming && !row.provisional ? (
              <DropdownMenu open={menuOpen} onOpenChange={setMenuOpen}>
                <DropdownMenuTrigger asChild>
                  <Button
                    ref={actionsRef}
                    size="icon-sm"
                    variant="ghost"
                    aria-label={t('webShell.rowActions', { title })}
                    disabled={busy}
                    className="absolute top-[3px] right-1 h-6 opacity-0 group-focus-within:opacity-100 group-hover:opacity-100 focus-visible:opacity-100 data-[state=open]:opacity-100 touch:static touch:h-11 touch:opacity-100"
                  >
                    <MoreHorizontal />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="chat-menu">
                  {menuItems(DropdownMenuItem, () => (
                    <DropdownMenuSeparator />
                  ))}
                </DropdownMenuContent>
              </DropdownMenu>
            ) : null}
          </div>
        </ContextMenuTrigger>
        {row.provisional ? null : (
          <ContextMenuContent className="chat-menu">
            {menuItems(ContextMenuItem, () => (
              <ContextMenuSeparator />
            ))}
          </ContextMenuContent>
        )}
      </ContextMenu>
      {error ? (
        <p
          id={`${row.key}-error`}
          role="alert"
          className="anim-fade-in px-2.5 pt-0.5 pb-1.5 text-small text-danger"
        >
          {error}
        </p>
      ) : null}
      {expanded && node.children.length > 0 ? (
        <ul role="list">
          <Rows quiet={reveal}>
            {node.children.map((child) => (
              <SessionItem
                key={child.row.key}
                {...props}
                node={child}
                depth={depth + 1}
                pinnedIndex={-1}
              />
            ))}
          </Rows>
        </ul>
      ) : null}
      <ResetSessionDialog
        open={confirmReset}
        onOpenChange={setConfirmReset}
        title={title}
        onCloseAutoFocus={(e) => {
          e.preventDefault()
          actionsRef.current?.focus()
        }}
        onConfirm={() =>
          void run(t('webShell.actionReset'), async () => {
            const { resetSession } = await import('@/views/chat/resetSession')
            await resetSession(rpc, row.key)
          })
        }
      />
      <AlertDialog open={confirmDelete} onOpenChange={setConfirmDelete}>
        <AlertDialogContent
          className="session-dialog"
          onCloseAutoFocus={(e) => {
            e.preventDefault()
            actionsRef.current?.focus()
          }}
        >
          <AlertDialogHeader className="flex-row items-start gap-3.5">
            <span aria-hidden className="session-dialog-tile">
              <Trash2 />
            </span>
            <div className="flex min-w-0 flex-col gap-1.5">
              <AlertDialogTitle className="break-words">
                {t('webShell.deleteTitle', { title })}
              </AlertDialogTitle>
              <AlertDialogDescription>{t('webShell.deleteBody')}</AlertDialogDescription>
            </div>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('webCommon.cancel')}</AlertDialogCancel>
            <AlertDialogAction destructive onClick={() => void confirmDeletion()}>
              {t('webShell.deleteConfirm')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Row>
  )
}
