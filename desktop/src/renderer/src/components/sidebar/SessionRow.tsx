import { Archive, Ban, ChevronRight, Clock3, MoreHorizontal, Pin } from 'lucide-react'
import {
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
} from 'react'
import { NavLink, useMatch } from 'react-router'
import { ModalShell } from '@/components/ModalShell'
import { useNeedsYouSessions } from '@/lib/needs-you'
import { childFromSessionRow } from '@/lib/session-panel/children'
import type { ListedSession } from '@/lib/session-panel/session-rows'
import { ACTIVITY_ICONS, StatusGlyph, activityStateLabel } from '@/views/activity/StatusGlyph'
import { PopMenu, type MenuPlace } from '~/components/menu/PopMenu'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'
import { shortAge } from '~/lib/relative-time'
import { useLive } from '~/stores/live'
import { useSessionMarks } from '~/stores/session-marks'
import { useSessionSelection } from '~/stores/session-selection'
import { useSessionTree } from '~/stores/session-tree'
import { useSessionView } from '~/stores/session-view'
import { isPinned, type SessionRow } from '~/stores/sessions'
import { fill } from '~/views/files/text'
import { SESSION_DRAG_TYPE } from '~/views/projects/logic'
import { noteLabel, statusLabel, subagentCount } from '~/views/session/logic'
import { SubagentAvatar } from '~/views/session/SubagentAvatar'
import { useSessionActions } from './session-actions'
import { SessionBulkMenuItems } from './SessionBulk'
import { SessionMenuItems } from './SessionMenu'
import { childLabel, isSubagentRow, SidebarTreeContext, TREE_INDENT, treeHolds } from './tree'

/** Route path for a session; keys carry colons, so they are encoded once. */
export function sessionPath(key: string): string {
  return `/sessions/${encodeURIComponent(key)}`
}

/**
 * A finished or waiting subagent's state, as a shape; a running one has the
 * row's light. Done and failed are the shared state glyphs'
 * (views/activity/StatusGlyph.tsx).
 */
const STATUS_ICON = {
  queued: Clock3,
  done: ACTIVITY_ICONS.done,
  failed: ACTIVITY_ICONS.failed,
  cancelled: Ban,
} as const

/**
 * One session row. Draggable so it can be filed into a project folder;
 * right-click (or the "…" that appears on hover) opens its menu; "Rename…"
 * turns the title into a field in place. The dot at the left is the state:
 * a pin, an archive box, a breathing light while a turn runs. Cmd-click and
 * Shift-click select rows instead of opening them; right-clicking inside a
 * selection of several opens the menu for all of them.
 *
 * A session with subagents has a disclosure at its left edge, their count,
 * a light beside the count while one of them runs, and the count tinted
 * while one of them is unread (closed, it speaks for what it hides); its subagents are
 * rows of the same kind in a group beneath it, one step in (`depth`). A
 * subagent's row shows the subagent's avatar where the state dot was, the
 * label the Session tab gives it, its state as an icon and in words, and
 * the unread dot on the avatar's corner; its age is in the tooltip, the
 * room it took is the label's:
 * under its parent, and just the same where it is drawn alone (pinned, filed
 * in another project, its parent not loaded). Right Arrow opens a row and
 * then steps into it, Left Arrow closes it or steps out to its parent.
 */
export function SessionRowLink({
  row,
  nested = false,
  depth = 0,
}: {
  row: SessionRow
  nested?: boolean
  depth?: number
}) {
  const tree = useContext(SidebarTreeContext)
  const node = tree?.byKey.get(row.key)
  const held = tree?.forced.has(row.key) ?? false
  const open = useSessionTree((s) => (held ? !s.shut.has(row.key) : s.open.has(row.key)))
  const openRow = useSessionTree((s) => s.setOpen)
  const shutRow = useSessionTree((s) => s.setShut)
  const unreadBelow = useSessionMarks((s) => (node ? treeHolds(node.children, s.unread) : false))
  const groupId = useId()
  const name = isSubagentRow(row) ? childLabel(row) : row.title
  const kids =
    node && node.children.length > 0
      ? {
          count: node.childCount,
          running: node.childRunning,
          unread: unreadBelow,
          open,
          groupId,
          // Held open by a search or a filter, a row closes for that search only.
          setOpen: (next: boolean) => (held ? shutRow(row.key, !next) : openRow(row.key, next)),
        }
      : null
  return (
    <>
      <SessionRowItem row={row} nested={nested} depth={depth} name={name} kids={kids} />
      {node && kids?.open ? (
        <div
          id={groupId}
          role="group"
          className="mac-session-group"
          aria-label={fill(t('session.tree.group'), { name })}
        >
          {node.children.map((kid) => (
            <SessionRowLink key={kid.row.key} row={kid.row} nested={nested} depth={depth + 1} />
          ))}
        </div>
      ) : null}
    </>
  )
}

/** What a row with subagents shows of them, and how it is opened. */
interface RowKids {
  count: number
  running: boolean
  /** One of them is unread. */
  unread: boolean
  open: boolean
  groupId: string
  setOpen(open: boolean): void
}

/** The row itself: `SessionRowLink` without the group beneath it. */
function SessionRowItem({
  row,
  nested,
  depth,
  name,
  kids,
}: {
  row: SessionRow
  nested: boolean
  depth: number
  /** The title, or a subagent's label. */
  name: string
  kids: RowKids | null
}) {
  const liveLocally = useLive((s) => s.ids.has(row.key))
  const live = row.live || liveLocally
  const pinned = isPinned(row)
  const archived = useSessionMarks((s) => s.archived.has(row.key))
  const unread = useSessionMarks((s) => s.unread.has(row.key))
  const showAge = useSessionView((s) => s.view.ages)
  const actions = useSessionActions(row)
  const selected = useSessionSelection((s) => s.keys.has(row.key))
  const several = useSessionSelection((s) => s.keys.size > 1)
  const bulk = selected && several

  const child = depth > 0
  const active = useMatch('/sessions/:key')?.params.key === row.key

  const [menu, setMenu] = useState<MenuPlace | null>(null)
  const [renaming, setRenaming] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const moreRef = useRef<HTMLButtonElement>(null)
  const linkRef = useRef<HTMLAnchorElement>(null)
  const closeMenu = useCallback(() => setMenu(null), [])

  // A child opened from elsewhere (the Session tab's row) is brought into
  // view once its parents have opened; a top-level row scrolls as it did.
  useEffect(() => {
    if (active && child) linkRef.current?.scrollIntoView?.({ block: 'nearest' })
  }, [active, child])

  /** The row above this group, or the first row inside this row's group. */
  function focusRow(where: 'parent' | 'first-child') {
    const item = linkRef.current?.closest('.mac-session-item')
    const target =
      where === 'parent'
        ? item?.closest('.mac-session-group')?.previousElementSibling
        : item?.nextElementSibling
    target?.querySelector<HTMLElement>('a.mac-session')?.focus()
  }

  function openMenu(place: MenuPlace) {
    // Finder: a right-click outside the selection makes this row the selection.
    const selection = useSessionSelection.getState()
    if (selection.keys.size > 0 && !selection.keys.has(row.key)) selection.select([row.key])
    setMenu(place)
  }

  function openAtRow() {
    const rect = linkRef.current?.getBoundingClientRect()
    if (rect) openMenu({ anchor: rect, align: 'start' })
  }

  function onKeyDown(e: KeyboardEvent<HTMLAnchorElement>) {
    const selection = useSessionSelection.getState()
    if (e.key === 'ContextMenu' || (e.key === 'F10' && e.shiftKey)) {
      e.preventDefault()
      openAtRow()
    } else if (e.key === 'Escape' && selection.keys.size > 0) {
      e.preventDefault()
      selection.clear()
    } else if (e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'a') {
      e.preventDefault()
      selection.selectAll()
    } else if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) {
      return
    } else if (e.key === 'ArrowRight' && kids) {
      e.preventDefault()
      if (kids.open) focusRow('first-child')
      else kids.setOpen(true)
    } else if (e.key === 'ArrowLeft' && (child || kids)) {
      e.preventDefault()
      if (kids?.open) kids.setOpen(false)
      else if (child) focusRow('parent')
    }
  }

  // A subagent's state, by the Session tab's reading of the same row.
  const status = isSubagentRow(row) ? childFromSessionRow(row.raw as ListedSession) : null
  const StatusIcon = status && status.status !== 'running' ? STATUS_ICON[status.status] : null
  const statusText = status ? statusLabel(status) : ''
  // A subagent's own progress note (`set_status`): tooltip text, never markup.
  const noteText = status?.statusNote ? noteLabel(status.statusNote) : ''
  const age = row.updatedAt ? shortAge(row.updatedAt) : ''
  // A pending approval or question in this session: the shared "needs you" glyph.
  const needsYou = useNeedsYouSessions().has(row.key)

  const stateGlyph = status ? (
    <span className="mac-session-face">
      <SubagentAvatar seed={row.key} size={16} />
      {unread ? <span className="mac-session-unread" aria-hidden /> : null}
    </span>
  ) : needsYou ? (
    <StatusGlyph
      state="needs_you"
      className="mac-session-glyph"
      label={activityStateLabel('needs_you')}
      data-needs-you
    />
  ) : live ? (
    <span className="mac-session-dot" data-live="true" aria-hidden />
  ) : pinned ? (
    <Pin className="mac-session-glyph" strokeWidth={2} aria-label={t('session.pinned')} />
  ) : archived ? (
    <Archive className="mac-session-glyph" strokeWidth={2} aria-label={t('session.archived')} />
  ) : (
    <span className="mac-session-dot" data-unread={unread} aria-hidden />
  )

  // Open, the subagents are on screen themselves: the count is for a closed row.
  const kidsText =
    kids && !kids.open
      ? subagentCount(kids.count) +
        (kids.running ? `, ${t('session.tree.running')}` : '') +
        (kids.unread ? `, ${t('session.tree.unread')}` : '')
      : ''
  const indent = { '--tree-indent': `${depth * TREE_INDENT}px` } as CSSProperties

  return (
    <div
      className="mac-session-item"
      style={child ? indent : undefined}
      data-depth={child ? depth : undefined}
      data-subagent={status ? true : undefined}
      data-parent={kids ? true : undefined}
      data-filed={nested ? true : undefined}
      data-menu={menu !== null}
      data-renaming={renaming}
      onContextMenu={(e) => {
        if (renaming) return
        e.preventDefault()
        openMenu({ at: { x: e.clientX, y: e.clientY } })
      }}
    >
      {/* Before the link, as it is drawn: Tab reaches the disclosure first. */}
      {kids ? (
        <button
          type="button"
          className="mac-session-twist app-no-drag"
          data-open={kids.open}
          aria-label={fill(t(kids.open ? 'session.tree.hide' : 'session.tree.show'), { name })}
          aria-expanded={kids.open}
          aria-controls={kids.open ? kids.groupId : undefined}
          onClick={(e) => {
            e.stopPropagation()
            kids.setOpen(!kids.open)
          }}
        >
          <ChevronRight className="size-2.5" strokeWidth={2.5} aria-hidden />
        </button>
      ) : null}
      {renaming ? (
        <div className="mac-session" data-nested={nested} data-live={live}>
          {stateGlyph}
          <RenameField
            value={name}
            label={t('session.rename.label')}
            onDone={(next) => {
              setRenaming(false)
              // Left as it was, the field holds what the row shows, which for
              // a subagent is its label and not its name: nothing to send.
              if (next !== null && next.trim() !== name.trim()) void actions.rename(next)
            }}
          />
        </div>
      ) : (
        <NavLink
          ref={linkRef}
          to={sessionPath(row.key)}
          className="mac-session app-no-drag"
          data-nested={nested}
          data-live={live}
          data-unread={unread}
          data-archived={archived}
          data-selected={selected}
          title={
            status
              ? [name, [statusText, age].filter(Boolean).join(' · '), noteText]
                  .filter(Boolean)
                  .join('\n')
              : row.title
          }
          data-status={status?.status}
          draggable
          onKeyDown={onKeyDown}
          onClick={(e) => {
            // Cmd and Shift select; without them the click opens the chat as
            // always, and clears the selection.
            const selection = useSessionSelection.getState()
            if (e.metaKey) {
              e.preventDefault()
              selection.toggle(row.key, nested)
            } else if (e.shiftKey) {
              e.preventDefault()
              selection.extend(row.key, nested)
            } else {
              selection.click(row.key, nested)
            }
          }}
          onDragStart={(e) => {
            e.dataTransfer.setData(SESSION_DRAG_TYPE, row.key)
            e.dataTransfer.setData('text/plain', name)
            e.dataTransfer.effectAllowed = 'move'
          }}
        >
          {stateGlyph}
          <span className="mac-session-title">
            {name}
            {status ? (
              <span className="sr-only">
                {`, ${statusText}`}
                {noteText ? `, ${noteText}` : ''}
                {unread ? `, ${t('session.unread')}` : ''}
              </span>
            ) : null}
          </span>
          {kidsText ? (
            <span className="mac-session-kids" title={kidsText} data-unread={kids?.unread}>
              <span aria-hidden>{kids?.count}</span>
              {kids?.running ? <span className="mac-session-kids__live" aria-hidden /> : null}
              <span className="sr-only">{kidsText}</span>
            </span>
          ) : null}
          {status && needsYou ? (
            <StatusGlyph
              state="needs_you"
              size={11}
              className="mac-session-status"
              label={activityStateLabel('needs_you')}
              data-needs-you
            />
          ) : status ? (
            <span className="mac-session-status" data-status={status.status} aria-hidden>
              {StatusIcon ? <StatusIcon size={11} strokeWidth={2.5} /> : <span />}
            </span>
          ) : null}
          {status ? null : showAge ? <span className="mac-session-age">{age}</span> : <span />}
        </NavLink>
      )}
      {renaming ? null : (
        <button
          ref={moreRef}
          type="button"
          className="mac-session-more app-no-drag"
          aria-label={t('session.more')}
          aria-haspopup="menu"
          aria-expanded={menu !== null}
          tabIndex={-1}
          onClick={(e) => {
            e.stopPropagation()
            const rect = e.currentTarget.getBoundingClientRect()
            if (menu) setMenu(null)
            else openMenu({ anchor: rect, align: 'end' })
          }}
        >
          <MoreHorizontal className="size-3.5" strokeWidth={2} aria-hidden />
        </button>
      )}
      {menu ? (
        <PopMenu
          place={menu}
          onClose={closeMenu}
          label={bulk ? t('session.bulk.menu.label') : t('session.menu.label')}
          triggerRef={moreRef}
        >
          {bulk ? (
            <SessionBulkMenuItems />
          ) : (
            <SessionMenuItems
              row={row}
              actions={actions}
              onRename={() => setRenaming(true)}
              onDelete={() => setConfirmDelete(true)}
            />
          )}
        </PopMenu>
      ) : null}
      {confirmDelete ? (
        <DeleteSessionConfirm
          name={name}
          onCancel={() => setConfirmDelete(false)}
          onConfirm={async () => {
            const ok = await actions.remove()
            if (!ok) setConfirmDelete(false)
          }}
        />
      ) : null}
    </div>
  )
}

/**
 * The title as a field: Return commits, Escape reverts, leaving the field
 * commits too (Finder's rename). Selected on open so typing replaces.
 * Project folders rename through it as well. `via` says how it ended: from
 * a key, focus is still in the field; from a blur, it is already on its way
 * to wherever the user sent it.
 */
export function RenameField({
  value,
  label,
  onDone,
}: {
  value: string
  label: string
  onDone: (next: string | null, via: 'key' | 'blur') => void
}) {
  const [draft, setDraft] = useState(value)
  const ref = useRef<HTMLInputElement>(null)
  const settled = useRef(false)
  useEffect(() => {
    ref.current?.focus()
    ref.current?.select()
  }, [])
  const finish = (next: string | null, via: 'key' | 'blur') => {
    if (settled.current) return
    settled.current = true
    onDone(next, via)
  }
  return (
    <input
      ref={ref}
      className="mac-session-rename app-no-drag"
      value={draft}
      aria-label={label}
      maxLength={200}
      spellCheck={false}
      onChange={(e) => setDraft(e.target.value)}
      onKeyDown={(e) => {
        if (e.key === 'Enter') {
          e.preventDefault()
          finish(draft, 'key')
        } else if (e.key === 'Escape') {
          e.preventDefault()
          e.stopPropagation()
          finish(null, 'key')
        }
      }}
      onBlur={() => finish(draft, 'blur')}
      onClick={(e) => e.stopPropagation()}
    />
  )
}

function DeleteSessionConfirm({
  name,
  onCancel,
  onConfirm,
}: {
  name: string
  onCancel: () => void
  onConfirm: () => Promise<void>
}) {
  const titleId = useId()
  const bodyId = useId()
  const [busy, setBusy] = useState(false)
  return (
    <ModalShell
      role="alertdialog"
      labelledBy={titleId}
      describedBy={bodyId}
      onClose={onCancel}
      dismissible={!busy}
      overlayClassName="proj-alert__overlay"
      className="proj-alert"
    >
      <h2 id={titleId} className="proj-alert__title">
        {t('session.delete.title')}
      </h2>
      <p id={bodyId} className="proj-alert__body">
        <strong>{name}</strong> — {t('session.delete.body')}
      </p>
      <div className="proj-alert__actions">
        <Button disabled={busy} onClick={onCancel}>
          {t('session.delete.cancel')}
        </Button>
        <Button
          variant="danger"
          disabled={busy}
          onClick={() => {
            setBusy(true)
            void onConfirm().finally(() => setBusy(false))
          }}
        >
          {t('session.delete.confirm')}
        </Button>
      </div>
    </ModalShell>
  )
}
