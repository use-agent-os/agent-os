import { OctagonPause, TriangleAlert } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webGithub'
import { ago, plain, until, type Pace } from '@/lib/github/logic'
import { errorText, holdText } from '@/lib/github/words'
import type { WorkStatusResult } from '@/lib/protocol/work.generated'
import { StatusDot } from '@/web/components/ui/badge'
import { GitHubLink, Setting } from './parts'

// Whether GitHub is being read. One quiet line while it is; when it is not, the
// reason in plain words, what to do about it and the setting that decides it.

function Facts({ children, lead }: { children: ReactNode; lead?: ReactNode }) {
  return (
    <p className="gh-facts">
      {lead}
      <span className="gh-facts-list">{children}</span>
    </p>
  )
}

/** Repository, account, agent and mode, as far as they are known. */
function Identity({ status }: { status: WorkStatusResult }) {
  const observe = status.acceptMode === 'observe'
  return (
    <>
      {status.accountLogin ? (
        <span>{t('webGithub.asAccount', { login: plain(status.accountLogin) })}</span>
      ) : null}
      {status.agentId ? <span>{t('webGithub.byAgent', { agent: status.agentId })}</span> : null}
      <span title={observe ? t('webGithub.modeObserveHint') : t('webGithub.modeOffHint')}>
        {observe ? t('webGithub.modeObserve') : t('webGithub.modeOff')}
      </span>
    </>
  )
}

function Repo({ repo }: { repo: string | null | undefined }) {
  if (!repo) return null
  return (
    <GitHubLink url={`https://github.com/${repo}`} className="gh-repo">
      {repo}
    </GitHubLink>
  )
}

/** What the line leads with: "Reading" only when that is known to go on. */
function lead(pace: Pace): string {
  switch (pace) {
    case 'reading':
      return t('webGithub.reading')
    case 'waiting':
      return t('webGithub.readingWaits')
    case 'starting':
      return t('webGithub.readingFirst')
    default:
      return t('webGithub.readingLast')
  }
}

export function Source({
  status,
  pace,
  now,
}: {
  status: WorkStatusResult
  pace: Pace
  now: number
}) {
  if (status.state === 'off') return null
  const read =
    status.lastOkAt != null
      ? t('webGithub.lastRead', { when: ago(status.lastOkAt, now) })
      : t('webGithub.neverRead')
  if (status.state === 'ready') {
    return (
      <section aria-label={t('webGithub.sourceLabel')} data-source="ready" data-pace={pace}>
        <Facts
          lead={<StatusDot tone={pace === 'reading' ? 'ok' : 'neutral'} className="gh-facts-dot" />}
        >
          <span className="gh-facts-lead">
            {lead(pace)} <Repo repo={status.repo} />
          </span>
          <Identity status={status} />
          <span>{read}</span>
          {status.nextPollAt != null ? (
            <span>{t('webGithub.nextRead', { when: until(status.nextPollAt, now) })}</span>
          ) : null}
        </Facts>
        {pace === 'starting' ? <p className="gh-note">{t('webGithub.firstReadHint')}</p> : null}
      </section>
    )
  }

  const failing = status.state === 'failing'
  const why = failing ? errorText(status.lastError) : holdText(status.reason)
  const Icon = failing ? TriangleAlert : OctagonPause
  return (
    <section
      aria-label={t('webGithub.sourceLabel')}
      data-source={status.state}
      data-ov-tone="warn"
      className="gh-notice"
    >
      <span aria-hidden className="gh-mark">
        <Icon />
      </span>
      <div className="gh-notice-body">
        <p className="gh-notice-kicker">
          {failing ? t('webGithub.failingTitle') : t('webGithub.blockedTitle')}
        </p>
        <h2 className="gh-notice-title">{why.title}</h2>
        <p>
          {failing ? null : (
            <span className="font-medium">
              {why.restart ? t('webGithub.restartEffect') : t('webGithub.blockedEffect')}{' '}
            </span>
          )}
          {why.fix}
        </p>
        {why.setting ? <Setting name={why.setting} /> : null}
        {why.command || why.detail ? (
          <dl className="gh-notice-facts">
            {why.command ? (
              <div>
                <dt>{t('webGithub.commandLabel')}</dt>
                <dd>
                  <code>{why.command}</code>
                </dd>
              </div>
            ) : null}
            {why.detail ? (
              <div>
                <dt>{t('webGithub.detailLabel')}</dt>
                <dd>
                  <code>{plain(why.detail)}</code>
                </dd>
              </div>
            ) : null}
          </dl>
        ) : null}
        <Facts>
          {status.repo ? <Repo repo={status.repo} /> : null}
          {failing ? <span>{tPlural('webGithub.failures', status.failures)}</span> : null}
          <span>{read}</span>
          {failing && status.nextPollAt != null ? (
            <span>{t('webGithub.nextTry', { when: until(status.nextPollAt, now) })}</span>
          ) : null}
          {status.state === 'held' ? (
            <span>
              <Link to="/settings/health" className="gh-link target">
                {t('webGithub.openHealth')}
              </Link>
            </span>
          ) : null}
        </Facts>
      </div>
    </section>
  )
}
