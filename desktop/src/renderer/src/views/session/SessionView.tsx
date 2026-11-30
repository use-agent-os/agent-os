import './session.css'
import { ChevronRight, Diff, MessagesSquare, Users } from 'lucide-react'
import { useEffect, useId, useRef, useState, type RefObject } from 'react'
import { changesReason, count } from '@/lib/session-panel/changes'
import { isLive } from '@/lib/session-panel/children'
import {
  useNow,
  useSessionChanges,
  useSessionChildren,
  type SessionChanges,
  type SessionChildren,
} from '@/lib/session-panel/use-session-children'
import { t } from '~/i18n'
import { fill } from '~/views/files/text'
import { OfflineScreen, useWorkspaceOffline } from '~/views/workspace/offline'
import { Banner, StateScreen, Wait } from '~/views/workspace/parts'
import { ChangesView } from './ChangesView'
import { useDesktopSessionPanelHost } from './host'
import { errorText, idleChanges, rovingRow, subagentCount } from './logic'
import { SubagentRow } from './SubagentRow'

export interface SessionViewProps {
  /** The session the panel is bound to; null where no conversation is open. */
  sessionKey: string | null
  /** The Session tab is the selected tab of an open panel. */
  active: boolean
}

/**
 * The workspace panel's Session tab: what the bound conversation did beyond
 * its transcript. Environment holds the workspace's changes since the
 * session's first checkpoint (hidden on an engine that cannot count them);
 * Subagents lists the runs it spawned, each opening its own conversation.
 * Renders `.sv` as the only child of its pane.
 *
 * The data and its refresh rules are the web console's own hooks
 * (`@/lib/session-panel`); the components and the stylesheet are the
 * desktop's.
 */
export function SessionView({ sessionKey, active }: SessionViewProps) {
  const offline = useWorkspaceOffline()
  // Every tab of the panel is mounted, shown or not. This one asks the engine
  // nothing until it has been shown for the bound conversation: with the
  // panel on Files, switching conversations costs no call.
  const [shownFor, setShownFor] = useState(active ? sessionKey : null)
  if (active ? shownFor !== sessionKey : shownFor !== null && shownFor !== sessionKey) {
    setShownFor(active ? sessionKey : null)
  }
  // As Files and Browser: an unreachable gateway is the whole tab.
  if (offline) {
    return (
      <div className="sv">
        <OfflineScreen reason={offline} />
      </div>
    )
  }
  if (sessionKey === null) {
    return (
      <div className="sv">
        <StateScreen
          icon={MessagesSquare}
          title={t('sessionTab.noSession.title')}
          body={t('sessionTab.noSession.body')}
        />
      </div>
    )
  }
  if (!active && shownFor !== sessionKey) return <div className="sv" />
  // One mount per session: another conversation starts on the overview, with
  // its own picked file and its own pages.
  return <SessionBody key={sessionKey} sessionKey={sessionKey} active={active} />
}

function SessionBody({ sessionKey, active }: { sessionKey: string; active: boolean }) {
  const host = useDesktopSessionPanelHost()
  const changes = useSessionChanges(sessionKey, active)
  const list = useSessionChildren(sessionKey, active, host)
  const [view, setView] = useState<'overview' | 'changes'>('overview')
  const changesRow = useRef<HTMLButtonElement>(null)
  const root = useRef<HTMLDivElement>(null)
  const returning = useRef(false)
  // Kept here, so leaving and re-entering the changes does not auto-load another page.
  const autoLoaded = useRef(false)
  const envHeading = useId()
  const subHeading = useId()

  // Back from the changes: focus returns to the row that opened them.
  useEffect(() => {
    if (view !== 'overview' || !returning.current) return
    returning.current = false
    changesRow.current?.focus({ preventScroll: true })
  }, [view])

  // The changes went away under the open view (the engine stopped answering
  // for them): land on the overview, not on nothing.
  const lost = view === 'changes' && !changes.supported
  useEffect(() => {
    if (!lost) return
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the view follows an external capability, and focus must move with it
    setView('overview')
    root.current?.focus({ preventScroll: true })
  }, [lost])

  if (view === 'changes' && changes.supported) {
    return (
      <ChangesView
        sessionKey={sessionKey}
        changes={changes}
        onBack={() => {
          returning.current = true
          setView('overview')
        }}
      />
    )
  }

  const live = list.children.filter((child) => isLive(child.status)).length
  return (
    <div className="sv" ref={root} tabIndex={-1}>
      {changes.supported ? (
        <section className="sv-group" aria-labelledby={envHeading}>
          <h3 className="sv-heading" id={envHeading}>
            {t('sessionTab.environment')}
          </h3>
          <ChangesRow changes={changes} rowRef={changesRow} onOpen={() => setView('changes')} />
        </section>
      ) : null}
      <section className="sv-group" data-fill="true" aria-labelledby={subHeading}>
        <h3 className="sv-heading" id={subHeading}>
          {t('sessionTab.subagents')}
          {list.phase === 'ready' && list.total > 0 ? (
            <>
              <span
                className="sv-count"
                data-live={live > 0 ? 'true' : undefined}
                aria-hidden="true"
              >
                {list.total}
              </span>
              <span className="sr-only">{`, ${subagentCount(list.total)}`}</span>
            </>
          ) : null}
        </h3>
        <Subagents list={list} active={active} autoLoaded={autoLoaded} />
      </section>
    </div>
  )
}

function ChangesRow({
  changes,
  onOpen,
  rowRef,
}: {
  changes: SessionChanges
  onOpen: () => void
  rowRef: RefObject<HTMLButtonElement | null>
}) {
  if (changes.phase === 'loading') {
    return (
      <div className="sv-row" aria-busy="true">
        <Diff className="sv-row__icon" size={15} strokeWidth={1.75} aria-hidden />
        <span className="sv-row__label">{t('sessionTab.changes')}</span>
        <span className="sr-only" role="status">
          {t('sessionTab.changes.loading')}
        </span>
      </div>
    )
  }
  if (changes.phase === 'error') {
    return (
      <Banner
        tone="danger"
        text={t('sessionTab.changes.failed')}
        rest={errorText(changes.error)}
        action={{ label: t('files.retry'), onClick: changes.retry }}
      />
    )
  }
  const summary = changes.summary ?? {}
  const added = count(summary.added)
  const removed = count(summary.removed)
  const available = summary.available !== false
  const partial = available && summary.partial === true
  const idle = idleChanges(changesReason(summary.reason))
  // The accessible name starts with the visible text: "Changes +83 −6".
  const label = available
    ? [
        removed > 0
          ? fill(t('sessionTab.changes.label.both'), { added, removed })
          : fill(t('sessionTab.changes.label.added'), { added }),
        ...(partial ? [t('sessionTab.changes.partial')] : []),
        t('sessionTab.changes.show'),
      ].join(', ')
    : fill(t('sessionTab.changes.label.none'), { state: idle })
  return (
    <button
      ref={rowRef}
      type="button"
      className="sv-row sv-row--action"
      aria-label={label}
      title={partial ? t('sessionTab.changes.partial.hint') : undefined}
      onClick={onOpen}
    >
      <Diff className="sv-row__icon" size={15} strokeWidth={1.75} aria-hidden />
      <span className="sv-row__label">{t('sessionTab.changes')}</span>
      {available ? (
        <span className="sv-counts" aria-hidden="true">
          {partial ? <span className="sv-row__note">{t('sessionTab.changes.partial')}</span> : null}
          <span className="sv-added">+{added}</span>
          {removed > 0 ? <span className="sv-removed">−{removed}</span> : null}
        </span>
      ) : (
        <span className="sv-row__note" aria-hidden="true">
          {idle}
        </span>
      )}
      <ChevronRight className="sv-row__chevron" size={14} strokeWidth={1.75} aria-hidden />
    </button>
  )
}

function Subagents({
  list,
  active,
  autoLoaded,
}: {
  list: SessionChildren
  active: boolean
  autoLoaded: { current: boolean }
}) {
  const running = list.children.some((child) => child.status === 'running')
  // One tick a second, only while a row is running and the tab is in front.
  const now = useNow(active && running)
  const more = useRef<HTMLButtonElement>(null)
  const { hasMore, loadMore } = list

  // The page after the first loads as its button scrolls into view; after
  // that one, it takes a press (a long list does not read itself in whole).
  useEffect(() => {
    const node = more.current
    if (!hasMore || !node || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver((entries) => {
      if (autoLoaded.current || !entries.some((entry) => entry.isIntersecting)) return
      autoLoaded.current = true
      loadMore()
    })
    observer.observe(node)
    return () => observer.disconnect()
  }, [hasMore, loadMore, autoLoaded])

  if (list.phase === 'loading') return <Wait label={t('sessionTab.subagents.loading')} />
  if (list.phase === 'error') {
    return (
      <Banner
        tone="danger"
        text={t('sessionTab.subagents.failed')}
        rest={errorText(list.error)}
        action={{ label: t('files.retry'), onClick: list.retry }}
      />
    )
  }
  if (list.children.length === 0) {
    return (
      <StateScreen
        icon={Users}
        title={t('sessionTab.subagents.empty.title')}
        body={t('sessionTab.subagents.empty.body')}
      />
    )
  }
  return (
    <>
      <ul
        className="sv-list"
        aria-label={t('sessionTab.subagents.list')}
        onKeyDown={(event) => {
          const next = rovingRow(
            event.currentTarget,
            '.sv-subagent',
            event.key,
            document.activeElement,
          )
          if (!next) return
          event.preventDefault()
          next.focus()
        }}
      >
        {list.children.map((child) => (
          <li key={child.key}>
            <SubagentRow child={child} now={now} />
          </li>
        ))}
        {hasMore ? (
          <li>
            <button
              ref={more}
              type="button"
              className="sv-more"
              // Busy, not disabled: the button keeps the focus it has.
              aria-disabled={list.loadingMore || undefined}
              onClick={() => loadMore()}
            >
              {list.loadingMore
                ? t('sessionTab.subagents.loadingMore')
                : t('sessionTab.subagents.more')}
            </button>
          </li>
        ) : null}
      </ul>
      {list.source === 'list' ? (
        <p className="sv-note">{t('sessionTab.subagents.fromList')}</p>
      ) : null}
    </>
  )
}
