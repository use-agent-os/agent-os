import { ChevronRight, Diff, Users } from 'lucide-react'
import {
  lazy,
  Suspense,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from 'react'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webSession'
import { EmptyState, ErrorState, Skeleton } from '@/web/components/ui/states'
import '@/web/styles/session-panel.css'
import '@/web/styles/workspace-panel.css'
import type { ToolTabProps } from '../registry'
import { changesReason, count, type ChangesSummaryWire } from '@/lib/session-panel/changes'
import { isLive } from '@/lib/session-panel/children'
import { childAvatars } from '@/lib/session-panel/child-avatars'
import { useWebSessionPanelHost } from './host'
import { SubagentRow } from './SubagentRow'
import {
  useNow,
  useSessionChanges,
  useSessionChildren,
  type SessionChanges,
  type SessionChildren,
} from '@/lib/session-panel/use-session-children'

// The diff view pulls in the source highlighter: its own chunk, loaded when opened.
const ChangesView = lazy(async () => ({ default: (await import('./ChangesView')).ChangesView }))

function errorText(error: unknown): string | undefined {
  return error instanceof Error ? error.message : undefined
}

/** The Changes row's right-hand side when there is nothing to count. */
function idleState(summary: ChangesSummaryWire): string {
  const reason = changesReason(summary.reason)
  if (reason === 'disabled') return t('webSession.sessionChangesOff')
  if (reason === 'no_checkpoints') return t('webSession.sessionChangesNone')
  return t('webSession.sessionChangesUnavailable')
}

function ChangesRow({
  changes,
  onOpen,
  rowRef,
}: {
  changes: SessionChanges
  onOpen(): void
  rowRef: React.RefObject<HTMLButtonElement | null>
}) {
  if (changes.phase === 'loading') {
    return (
      <div className="ws-session-row" aria-busy="true">
        <Diff aria-hidden className="ws-session-row-icon" />
        <span className="ws-session-row-label">{t('webSession.sessionChanges')}</span>
        <Skeleton className="h-4 w-14" />
        <span className="sr-only">{t('webSession.sessionChangesLoading')}</span>
      </div>
    )
  }
  if (changes.phase === 'error') {
    return (
      <ErrorState
        title={t('webSession.sessionChangesFailed')}
        message={errorText(changes.error)}
        onRetry={changes.retry}
        retrying={changes.retrying}
      />
    )
  }
  const summary = changes.summary ?? {}
  const added = count(summary.added)
  const removed = count(summary.removed)
  const available = summary.available !== false
  const partial = available && summary.partial === true
  // The accessible name starts with the visible text: "Changes +83 −6".
  const label = available
    ? [
        removed > 0
          ? t('webSession.sessionChangesLabelBoth', { added, removed })
          : t('webSession.sessionChangesLabelAdded', { added }),
        ...(partial ? [t('webSession.sessionChangesPartial')] : []),
        t('webSession.sessionChangesShow'),
      ].join(', ')
    : t('webSession.sessionChangesNoneLabel', { state: idleState(summary) })
  return (
    <button
      ref={rowRef}
      type="button"
      onClick={onOpen}
      aria-label={label}
      title={partial ? t('webSession.sessionChangesPartialHint') : undefined}
      className="ws-session-row ws-session-row--action target"
    >
      <Diff aria-hidden className="ws-session-row-icon" />
      <span className="ws-session-row-label">{t('webSession.sessionChanges')}</span>
      {available ? (
        <span className="ws-session-counts" aria-hidden>
          {partial ? (
            <span className="ws-session-row-note">{t('webSession.sessionChangesPartial')}</span>
          ) : null}
          <span className="ws-count-added">+{added}</span>
          {removed > 0 ? <span className="ws-count-removed">−{removed}</span> : null}
        </span>
      ) : (
        <span className="ws-session-row-note" aria-hidden>
          {idleState(summary)}
        </span>
      )}
      <ChevronRight aria-hidden className="ws-session-chevron" />
    </button>
  )
}

function SubagentsSkeleton() {
  return (
    <div className="flex flex-col gap-2 px-2 py-1.5" aria-hidden>
      {[72, 58, 64].map((width, i) => (
        <div key={i} className="flex items-center gap-2.5">
          <Skeleton className="size-6 rounded-lg" />
          <Skeleton className="h-4" style={{ width: `${width}%` }} />
        </div>
      ))}
    </div>
  )
}

/** Up and Down move between rows, Home and End to the ends. */
function onListKeyDown(e: KeyboardEvent<HTMLUListElement>) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return
  const rows = [...e.currentTarget.querySelectorAll<HTMLElement>('.ws-subagent')]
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

function SubagentsBody({
  list,
  active,
  autoLoaded,
}: {
  list: SessionChildren
  active: boolean
  /** Owned by the tab, so leaving and re-entering the changes view does not reset it. */
  autoLoaded: { current: boolean }
}) {
  const running = list.children.some((child) => child.status === 'running')
  const now = useNow(active && running)
  // By spawn order, so a child keeps its avatar as others finish or more load.
  const avatars = useMemo(() => childAvatars(list.children), [list.children])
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

  if (list.phase === 'loading') return <SubagentsSkeleton />
  if (list.phase === 'error') {
    return (
      <div className="px-1">
        <ErrorState
          title={t('webSession.sessionSubagentsFailed')}
          message={errorText(list.error)}
          onRetry={list.retry}
          retrying={list.retrying}
        />
      </div>
    )
  }
  if (list.children.length === 0) {
    return (
      <EmptyState
        size="sm"
        icon={<Users />}
        title={t('webSession.sessionSubagentsEmptyTitle')}
        description={t('webSession.sessionSubagentsEmptyBody')}
        className="ws-session-empty"
      />
    )
  }
  return (
    <>
      <ul
        aria-label={t('webSession.sessionSubagentsList')}
        onKeyDown={onListKeyDown}
        className="ws-session-list scroll-contained"
      >
        {list.children.map((child) => (
          <li key={child.key}>
            <SubagentRow child={child} now={now} avatar={avatars.get(child.key)} />
          </li>
        ))}
        {hasMore ? (
          <li>
            <button
              ref={more}
              type="button"
              onClick={() => loadMore()}
              disabled={list.loadingMore}
              className="ws-session-more target"
            >
              {list.loadingMore
                ? t('webSession.sessionSubagentsLoadingMore')
                : t('webSession.sessionSubagentsMore')}
            </button>
          </li>
        ) : null}
      </ul>
      {list.source === 'list' ? (
        <p className="ws-session-note">{t('webSession.sessionSubagentsFromList')}</p>
      ) : null}
    </>
  )
}

/**
 * The Session tab: what this session did beyond its transcript. Environment
 * holds the workspace's changes since the session's first checkpoint (hidden
 * on a gateway that cannot count them); Subagents lists the runs it spawned,
 * each opening its own session.
 */
export function SessionTab(props: ToolTabProps) {
  // Another session starts from the overview, with its own picked file and pages.
  return <SessionTabBody key={props.sessionKey} {...props} />
}

function SessionTabBody({ sessionKey, active }: ToolTabProps) {
  const changes = useSessionChanges(sessionKey, active)
  const list = useSessionChildren(sessionKey, active, useWebSessionPanelHost())
  const [view, setView] = useState<'overview' | 'changes'>('overview')
  const changesRow = useRef<HTMLButtonElement>(null)
  const root = useRef<HTMLDivElement>(null)
  const returning = useRef(false)
  const autoLoaded = useRef(false)
  const envHeading = useId()
  const subHeading = useId()

  // Back from the changes: focus returns to the row that opened them.
  useEffect(() => {
    if (view !== 'overview' || !returning.current) return
    returning.current = false
    changesRow.current?.focus()
  }, [view])

  // The changes went away under the open view: land on the overview, not on nothing.
  const lost = view === 'changes' && !changes.supported
  useEffect(() => {
    if (!lost) return
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the view follows an external capability (the gateway stopped answering), and focus must move with it
    setView('overview')
    root.current?.focus()
  }, [lost])

  if (view === 'changes' && changes.supported) {
    return (
      <Suspense
        fallback={
          <div className="flex flex-col gap-2 p-4" aria-hidden>
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-5 w-3/4" />
          </div>
        }
      >
        <ChangesView
          sessionKey={sessionKey}
          changes={changes}
          onBack={() => {
            returning.current = true
            setView('overview')
          }}
        />
      </Suspense>
    )
  }

  const live = list.children.filter((child) => isLive(child.status)).length
  return (
    <div ref={root} tabIndex={-1} className="ws-session">
      {changes.supported ? (
        <section aria-labelledby={envHeading} className="ws-session-group">
          <h3 id={envHeading} className="ws-session-heading">
            {t('webSession.sessionEnvironment')}
          </h3>
          <ChangesRow changes={changes} rowRef={changesRow} onOpen={() => setView('changes')} />
        </section>
      ) : null}
      <section aria-labelledby={subHeading} className="ws-session-group ws-session-group--fill">
        <h3 id={subHeading} className="ws-session-heading">
          {t('webSession.sessionSubagents')}
          {list.phase === 'ready' && list.total > 0 ? (
            <>
              <span className="ws-session-count" data-live={live > 0 || undefined} aria-hidden>
                {list.total}
              </span>
              <span className="sr-only">
                {`, ${tPlural('webSession.sessionSubagentsCount', list.total)}`}
              </span>
            </>
          ) : null}
        </h3>
        <SubagentsBody list={list} active={active} autoLoaded={autoLoaded} />
      </section>
    </div>
  )
}
