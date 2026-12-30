import { ArrowRight, Check, ChevronRight, CloudOff, Loader2, TriangleAlert } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { formatNumber, t, tPlural } from '@/i18n'
import '@/i18n/en/webPagesOverview'
import type { AttentionItem } from '@/lib/attention-inbox'
import { cn } from '@/lib/utils'
import { StatusGlyph } from '@/views/activity/StatusGlyph'
import { relTimeLabel } from '@/views/sessions/logic'
import { Card } from '@/web/components/ui/card'
import { TicketName, TO_TICKET } from '@/web/features/github/waiting'
import { needsRow, type NeedsList, type NeedsState } from './needs-you'
import { staggerStyle } from './overview-ui'

// Home's first region: what is stopped until the operator acts, then what
// only wants a look. Every row is a plain link to where it is dealt with.
// Nothing here is a live region: the Inbox badge and the approval tray already
// announce what arrives.

function Row({ item, quiet }: { item: AttentionItem; quiet: boolean }) {
  const row = needsRow(item)
  return (
    <li>
      <Link
        to={row.to}
        state={row.ticket ? TO_TICKET : undefined}
        viewTransition
        data-quiet={quiet || undefined}
        className="hm-need group/need"
      >
        <span aria-hidden className="hm-need-glyph">
          <StatusGlyph state={row.state} size={quiet ? 14 : 18} />
        </span>
        <span className="hm-need-text">
          <span
            title={row.ticket ? undefined : row.title}
            className={cn('hm-need-title', row.mono && 'font-mono tracking-tight')}
          >
            {row.ticket ? <TicketName ticket={row.ticket} mark /> : row.title}
          </span>{' '}
          {row.meta ? <span className="hm-need-meta">{row.meta}</span> : null}
        </span>{' '}
        {item.createdAt !== null ? (
          <span className="hm-need-age">{relTimeLabel(item.createdAt)}</span>
        ) : null}
        <ChevronRight aria-hidden className="hm-need-chevron" />
      </Link>
    </li>
  )
}

function Group({
  id,
  title,
  count,
  more = false,
  items,
  quiet = false,
}: {
  id: string
  title: string
  count: number
  /** The gateway has more than it lists. */
  more?: boolean
  items: readonly AttentionItem[]
  quiet?: boolean
}) {
  // A group the cut left no row for is counted in the footer.
  if (items.length === 0) return null
  return (
    <div className="hm-needs-group">
      <h3 id={id} className="hm-needs-label">
        {title}{' '}
        <span className="text-text tabular-nums">
          {more ? t('webPagesOverview.countAtLeast', { count }) : formatNumber(count)}
        </span>
      </h3>
      <ul role="list" aria-labelledby={id}>
        {items.map((item) => (
          <Row key={item.id} item={item} quiet={quiet} />
        ))}
      </ul>
    </div>
  )
}

function InboxLink({ total, more = false }: { total: number; more?: boolean }) {
  return (
    <Link to="/inbox" viewTransition className="hm-more target group/more">
      {t('webPagesOverview.homeNeedsOpenInbox')}{' '}
      {total > 0 ? (
        <span className="text-text-muted tabular-nums">
          <span aria-hidden>
            {formatNumber(total)}
            {more ? '+' : null}
          </span>
          <span className="sr-only">
            {more
              ? t('webPagesOverview.homeNeedsItemsAtLeast', { count: total })
              : tPlural('webPagesOverview.homeNeedsItems', total)}
          </span>
        </span>
      ) : null}
      <ArrowRight aria-hidden />
    </Link>
  )
}

/** One line in place of the list: nothing to show, or nothing that can be claimed. */
function Line({
  tone,
  icon,
  title,
  hint,
  link,
}: {
  tone: 'ok' | 'warn' | 'neutral'
  icon: ReactNode
  title: string
  hint?: string
  link?: ReactNode
}) {
  return (
    <div data-ov-tone={tone} className="hm-needs-line">
      <span aria-hidden className="hm-needs-mark">
        {icon}
      </span>
      <p className="min-w-0 flex-1">
        <span className="font-semibold">{title}</span>{' '}
        {hint ? <span className="hm-needs-hint">{hint}</span> : null}
      </p>
      {link}
    </div>
  )
}

function StateLink({ to, children }: { to: string; children: ReactNode }) {
  return (
    <Link to={to} viewTransition className="hm-more target group/more">
      {children}
      <ArrowRight aria-hidden />
    </Link>
  )
}

function lineFor(
  state: Exclude<NeedsState, 'items'>,
  {
    findings,
    total,
    unloaded,
    versionMismatch,
  }: { findings: number; total: number; unloaded: number; versionMismatch: boolean },
) {
  const health = (
    <StateLink to="/settings/health">{t('webPagesOverview.homeNeedsHealthLink')}</StateLink>
  )
  switch (state) {
    case 'clear':
      return (
        <Line
          tone="ok"
          icon={<Check />}
          title={t('webPagesOverview.homeNeedsClear')}
          hint={t('webPagesOverview.homeNeedsClearHint')}
          link={<InboxLink total={total} />}
        />
      )
    case 'checking':
      return (
        <Line
          tone="neutral"
          icon={<Loader2 className="animate-spin" />}
          title={t('webPagesOverview.homeNeedsChecking')}
        />
      )
    case 'offline':
      return (
        <Line
          tone="warn"
          icon={<CloudOff />}
          title={t('webPagesOverview.homeNeedsOffline')}
          hint={t('webPagesOverview.homeNeedsOfflineHint')}
          // Between two versions the fix is the Reload in the shell's own notice.
          link={
            versionMismatch ? null : (
              <StateLink to="/settings/gateway">
                {t('webPagesOverview.homeNeedsOfflineLink')}
              </StateLink>
            )
          }
        />
      )
    case 'unread':
      return (
        <Line
          tone="warn"
          icon={<TriangleAlert />}
          title={
            unloaded > 0
              ? tPlural('webPagesOverview.homeNeedsUnloaded', unloaded)
              : t('webPagesOverview.homeNeedsFailed')
          }
          hint={unloaded > 0 ? undefined : t('webPagesOverview.homeNeedsUnreadHint')}
          link={<InboxLink total={total} />}
        />
      )
    case 'failed':
      return (
        <Line
          tone="warn"
          icon={<TriangleAlert />}
          title={t('webPagesOverview.homeNeedsFailed')}
          hint={t('webPagesOverview.homeNeedsFailedHint')}
          link={health}
        />
      )
    default:
      return (
        <Line
          tone="warn"
          icon={<TriangleAlert />}
          title={tPlural('webPagesOverview.homeNeedsFindings', Math.max(1, findings))}
          link={health}
        />
      )
  }
}

/** What the shown rows leave out: "2 more waiting · 4 to review". */
function notShown({ review, moreWaiting, moreReview }: NeedsList, more: boolean): string {
  return [
    moreWaiting > 0
      ? more
        ? t('webPagesOverview.homeNeedsMoreWaitingAtLeast', { count: moreWaiting })
        : tPlural('webPagesOverview.homeNeedsMoreWaiting', moreWaiting)
      : null,
    moreReview > 0
      ? review.length > 0
        ? tPlural('webPagesOverview.homeNeedsMoreReview', moreReview)
        : tPlural('webPagesOverview.homeNeedsReviewCount', moreReview)
      : null,
  ]
    .filter(Boolean)
    .join(' · ')
}

export function NeedsYou({
  state,
  list,
  total,
  more,
  findings,
  offline,
  versionMismatch,
  partial,
  unloaded,
}: {
  state: NeedsState
  list: NeedsList
  /** What the Inbox and its badge count. */
  total: number
  /** The gateway has more GitHub tickets than it lists: what is counted is "at least". */
  more: boolean
  /** Doctor findings to fix, for the state that has nothing else to list. */
  findings: number
  offline: boolean
  /** The gateway refused this console's version. */
  versionMismatch: boolean
  /** Part of the inbox could not be read. */
  partial: boolean
  /** Requests known to wait that no row shows, because their read failed. */
  unloaded: number
}) {
  const title = (
    <h2 id="home-needs" className={state === 'items' ? 'hm-needs-title' : 'sr-only'}>
      {t('webPagesOverview.homeNeeds')}
    </h2>
  )
  if (state !== 'items') {
    return (
      <section
        aria-labelledby="home-needs"
        data-area="needs"
        data-state={state}
        className="hm-rise"
        style={staggerStyle(0)}
      >
        {title}
        {lineFor(state, { findings, total, unloaded, versionMismatch })}
      </section>
    )
  }
  return (
    <Card asChild padding="none">
      <section
        aria-labelledby="home-needs"
        data-area="needs"
        data-state={state}
        data-ov-tone={list.waitingCount > 0 ? 'warn' : 'neutral'}
        className="hm-lead hm-needs hm-rise"
        style={staggerStyle(0)}
      >
        <header className="hm-needs-head">
          {title}
          {offline ? (
            <p className="text-small text-text-muted">{t('webPagesOverview.homeNeedsStale')}</p>
          ) : null}
        </header>
        <Group
          id="home-needs-waiting"
          title={t('webPagesOverview.homeNeedsWaiting')}
          count={list.waitingCount}
          more={more}
          items={list.waiting}
        />
        <Group
          id="home-needs-review"
          title={t('webPagesOverview.homeNeedsReview')}
          count={list.reviewCount}
          items={list.review}
          quiet
        />
        {partial && !offline ? (
          <p className="hm-needs-gap">
            <TriangleAlert aria-hidden />
            {unloaded > 0
              ? tPlural('webPagesOverview.homeNeedsUnloaded', unloaded)
              : t('webPagesOverview.homeNeedsPartial')}
          </p>
        ) : null}
        <footer className="hm-needs-foot">
          <p className="min-w-0 flex-1 text-text-muted">{notShown(list, more)}</p>
          <InboxLink total={total} more={more} />
        </footer>
      </section>
    </Card>
  )
}
