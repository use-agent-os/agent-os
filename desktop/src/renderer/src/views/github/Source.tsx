import { OctagonPause, TriangleAlert } from 'lucide-react'
import type { ReactNode } from 'react'
import { t as tShared, tPlural } from '@/i18n'
import '@/i18n/en/webGithub'
import { ago, until, type Pace } from '@/lib/github/logic'
import { Shown } from '@/lib/github/marks'
import { errorText, holdText } from '@/lib/github/words'
import type { WorkStatusResult } from '@/lib/protocol/work.generated'
import { t } from '~/i18n'
import { useAttentionPanel } from '~/stores/attention'
import { CommandChip, LinkButton } from '~/views/workspace/parts'
import { GitHubLink, Setting, Untrusted } from './parts'

// Whether GitHub is being read. One quiet line while it is; when it is not, the
// reason in plain words, what to do about it and the setting that decides it.

/** Repository, account, agent and mode, as far as they are known. */
function Identity({ status }: { status: WorkStatusResult }) {
  const observe = status.acceptMode === 'observe'
  return (
    <>
      {status.accountLogin ? (
        <span>
          <Untrusted>
            {tShared('webGithub.asAccount', { login: status.accountLogin.trim() })}
          </Untrusted>
        </span>
      ) : null}
      {status.agentId ? (
        <span>{tShared('webGithub.byAgent', { agent: status.agentId })}</span>
      ) : null}
      <span
        title={observe ? tShared('webGithub.modeObserveHint') : tShared('webGithub.modeOffHint')}
      >
        {observe ? tShared('webGithub.modeObserve') : tShared('webGithub.modeOff')}
      </span>
    </>
  )
}

function Repo({ repo }: { repo: string | null | undefined }) {
  if (!repo) return null
  return (
    <GitHubLink url={`https://github.com/${repo}`} className="ghv-repo">
      <Shown name>{repo}</Shown>
    </GitHubLink>
  )
}

/** What the line leads with: "Reading" only when that is known to go on. */
function lead(pace: Pace): string {
  switch (pace) {
    case 'reading':
      return tShared('webGithub.reading')
    case 'waiting':
      return tShared('webGithub.readingWaits')
    case 'starting':
      return tShared('webGithub.readingFirst')
    default:
      return tShared('webGithub.readingLast')
  }
}

const Facts = ({ children }: { children: ReactNode }) => (
  <p className="ghv-facts">
    <span className="ghv-facts__list">{children}</span>
  </p>
)

export function Source({
  status,
  pace,
  now,
}: {
  status: WorkStatusResult
  pace: Pace
  now: number
}) {
  const openNeedsYou = useAttentionPanel((s) => s.setOpen)
  if (status.state === 'off') return null
  const read =
    status.lastOkAt != null
      ? tShared('webGithub.lastRead', { when: ago(status.lastOkAt, now) })
      : tShared('webGithub.neverRead')
  if (status.state === 'ready') {
    return (
      <section
        aria-label={tShared('webGithub.sourceLabel')}
        data-source="ready"
        data-pace={pace}
        className="ghv-source"
      >
        <span className="mac-light" aria-hidden />
        <Facts>
          <span className="ghv-source__lead">
            {lead(pace)} <Repo repo={status.repo} />
          </span>
          <Identity status={status} />
          <span>{read}</span>
          {status.nextPollAt != null ? (
            <span>{tShared('webGithub.nextRead', { when: until(status.nextPollAt, now) })}</span>
          ) : null}
        </Facts>
        {pace === 'starting' ? (
          <p className="ghv-note">{tShared('webGithub.firstReadHint')}</p>
        ) : null}
      </section>
    )
  }

  const failing = status.state === 'failing'
  const why = failing ? errorText(status.lastError) : holdText(status.reason)
  const Icon = failing ? TriangleAlert : OctagonPause
  return (
    <section
      aria-label={tShared('webGithub.sourceLabel')}
      data-source={status.state}
      className="ghv-trouble"
    >
      <span className="ghv-trouble__mark" aria-hidden>
        <Icon size={16} strokeWidth={1.75} />
      </span>
      <div className="ghv-trouble__body">
        <p className="ghv-trouble__kicker">
          {failing ? tShared('webGithub.failingTitle') : tShared('webGithub.blockedTitle')}
        </p>
        <h2 className="ghv-trouble__title">{why.title}</h2>
        <p>
          {failing ? null : (
            <strong>
              {why.restart
                ? tShared('webGithub.restartEffect')
                : tShared('webGithub.blockedEffect')}{' '}
            </strong>
          )}
          {why.fix}
        </p>
        {why.setting ? <Setting name={why.setting} /> : null}
        {why.command ? <CommandChip command={why.command} /> : null}
        {why.detail ? (
          <p className="ghv-trouble__detail">
            <span className="ghv-muted">{tShared('webGithub.detailLabel')}</span>{' '}
            <code>
              <Shown name>{why.detail}</Shown>
            </code>
          </p>
        ) : null}
        <Facts>
          {status.repo ? (
            <span>
              <Repo repo={status.repo} />
            </span>
          ) : null}
          {failing ? <span>{tPlural('webGithub.failures', status.failures)}</span> : null}
          <span>{read}</span>
          {failing && status.nextPollAt != null ? (
            <span>{tShared('webGithub.nextTry', { when: until(status.nextPollAt, now) })}</span>
          ) : null}
        </Facts>
        {/* What holds the whole gateway back is explained there: the app has no page for it. */}
        {status.state === 'held' ? (
          <LinkButton onClick={() => openNeedsYou(true)}>{t('github.openNeedsYou')}</LinkButton>
        ) : null}
      </div>
    </section>
  )
}
