import { useCallback, useEffect, useMemo } from 'react'
import { useMatch } from 'react-router'
import { flattenSessionTree, indexSessionTree, sessionAncestors } from '@/lib/session-tree'
import { t } from '~/i18n'
import { useLive } from '~/stores/live'
import { useSessionMarks } from '~/stores/session-marks'
import { useSessionSelection } from '~/stores/session-selection'
import { useSessionTree } from '~/stores/session-tree'
import { useSessionView } from '~/stores/session-view'
import { isPinned, useSessions, type SessionRow } from '~/stores/sessions'
import { useUi } from '~/stores/ui'
import { agentIds, hasActiveFilter, orderRows, sectionRows, visibleSlots } from './logic'
import { useAdoptLocalPins } from './session-actions'
import { SessionBulkDelete } from './SessionBulk'
import { SessionRowLink } from './SessionRow'
import { SessionViewMenu } from './SessionViewMenu'
import { buildSidebarTree, SidebarTreeContext } from './tree'

export { sessionPath } from './SessionRow'

/**
 * Pinned chats first, then every remaining visible session once.
 */
export function SessionList() {
  const query = useUi((s) => s.sessionQuery)
  const { rows, loading, error } = useSessions()
  const view = useSessionView((s) => s.view)
  const setView = useSessionView((s) => s.set)
  const archived = useSessionMarks((s) => s.archived)
  const unread = useSessionMarks((s) => s.unread)
  const liveIds = useLive((s) => s.ids)
  const setVisible = useSessionSelection((s) => s.setVisible)
  useAdoptLocalPins(rows, !loading && !error)

  // Nested first, then the filters, then the search: a match keeps its place
  // under its parent. Everything below works on the top-level rows; a row
  // draws its own children.
  const tree = useMemo(
    () => buildSidebarTree(rows, view, { archived, unread }, liveIds, query),
    [rows, view, archived, unread, liveIds, query],
  )
  const matched = useMemo(() => tree.shown.map((node) => node.row), [tree])
  const treeContext = useMemo(
    () => ({ byKey: indexSessionTree(tree.shown, (row) => row.key).byKey, forced: tree.forced }),
    [tree],
  )

  // Opening a child (from the Session tab, a notification, a relaunch) opens
  // the rows above it. Once per session opened, so it runs again for a
  // sibling under the same parents: closing one by hand sticks only until
  // another session is opened.
  const activeKey = useMatch('/sessions/:key')?.params.key ?? ''
  const openAll = useSessionTree((s) => s.openAll)
  const parentOf = useMemo(() => indexSessionTree(tree.full, (row) => row.key).parentOf, [tree])
  const above = useMemo(
    () => (activeKey ? sessionAncestors(parentOf, activeKey) : []),
    [parentOf, activeKey],
  ).join('\n')
  useEffect(() => {
    if (above) openAll(above.split('\n'))
  }, [activeKey, above, openAll])

  // A parent closed by hand during a search is closed for that search only.
  const clearShut = useSessionTree((s) => s.clearShut)
  useEffect(() => clearShut, [query, view, clearShut])
  const openKeys = useSessionTree((s) => s.open)
  const shutKeys = useSessionTree((s) => s.shut)
  /** The rows as drawn: each with the children its disclosure shows. */
  const drawn = useCallback(
    (list: readonly SessionRow[]): SessionRow[] =>
      flattenSessionTree(
        list.flatMap((row) => treeContext.byKey.get(row.key) ?? []),
        (row) => (treeContext.forced.has(row.key) ? !shutKeys.has(row.key) : openKeys.has(row.key)),
      ).map((slot) => slot.row),
    [treeContext, openKeys, shutKeys],
  )

  const pinned = useMemo(
    () => orderRows(matched.filter(isPinned), view, { unread }),
    [matched, view, unread],
  )

  const sections = useMemo(() => {
    const loose = matched.filter((r) => !isPinned(r))
    const ordered = orderRows(loose, view, { unread })
    return sectionRows(ordered, view, {
      today: t('group.today'),
      yesterday: t('group.yesterday'),
      week: t('group.week'),
      agent: (id) => id,
    })
  }, [matched, unread, view])

  // Shift-click ranges over the visible rows, in the order drawn.
  const visible = useMemo(() => {
    return visibleSlots(
      sections.map((s) => ({ items: drawn(s.items) })),
      drawn(pinned),
    )
  }, [sections, pinned, drawn])
  useEffect(() => setVisible(visible), [visible, setVisible])
  useEffect(() => () => setVisible([]), [setVisible])

  const agents = useMemo(() => agentIds(rows), [rows])
  const hidden = hasActiveFilter(view) ? rows.length - tree.narrowed : 0

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-2 pb-2">
      <SidebarTreeContext.Provider value={treeContext}>
        {pinned.length > 0 ? (
          <section aria-label={t('view.section.pinned')}>
            <div className="mac-section">{t('view.section.pinned')}</div>
            {pinned.map((row) => (
              <SessionRowLink key={row.key} row={row} />
            ))}
          </section>
        ) : null}
        <div className="mac-section flex items-center justify-between">
          <span>{t('sidebar.sessions')}</span>
          <SessionViewMenu agents={agents} />
        </div>
        {loading ? (
          <p className="px-2.5 py-1 text-[11.5px] text-dim">{t('sidebar.sessions.loading')}</p>
        ) : null}
        {error ? <p className="px-2.5 py-1 text-[11.5px] text-danger">{error}</p> : null}
        {!loading && !error && rows.length === 0 ? (
          <p className="px-2.5 py-1 text-[11.5px] text-dim">{t('sidebar.sessions.empty')}</p>
        ) : null}
        {sections.map(({ key, label, items }) => (
          <div key={key}>
            {label ? <div className="mac-divider">{label}</div> : null}
            {items.map((row) => (
              <SessionRowLink key={row.key} row={row} />
            ))}
          </div>
        ))}
        {hidden > 0 ? (
          <p className="mac-list-hint">
            {hidden} {hidden === 1 ? t('view.hidden.one') : t('view.hidden.many')}
            <button
              type="button"
              className="app-no-drag"
              onClick={() => setView({ status: 'all', agent: null, archived: false })}
            >
              {t('view.hidden.clear')}
            </button>
          </p>
        ) : null}
      </SidebarTreeContext.Provider>
      <SessionBulkDelete />
    </div>
  )
}
