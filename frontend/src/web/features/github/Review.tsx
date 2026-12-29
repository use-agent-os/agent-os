import { ArrowLeft, CircleCheck, CircleX, GitPullRequest, Info, OctagonPause } from 'lucide-react'
import { useCallback, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router'
import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import '@/i18n/en/webSetup'
import { useGatewayMethods } from '@/lib/gateway-methods'
import type { WorkChange, WorkChangeChecks } from '@/lib/protocol/work_change.generated'
import { useNow } from '@/lib/useNow'
import { Badge } from '@/web/components/ui/badge'
import { Button } from '@/web/components/ui/button'
import { PageHeader } from '@/web/components/ui/page-header'
import { EmptyState, LoadingRegion, Skeleton, StaleBadge } from '@/web/components/ui/states'
import '@/web/styles/overview.css'
import '@/web/styles/page-github.css'
import '@/web/styles/page-github-review.css'
import { useDocumentVisible } from '@/web/shell/session-data'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import { errorCode, githubUrl, plain, threadName } from './logic'
import { hasMarks, Shown, ShownLines, spelled } from './marks'
import { GitHubLink, ReadError, Setting, When } from './parts'
import { commandLine, duration, holdOf, movedOn } from './review-logic'
import { DecideDialog, type Decision } from './ReviewDialog'
import { Files } from './ReviewFiles'
import { Section } from './ReviewSection'
import { useReview, useTicketWaits } from './use-review'
import { UNLOCK_COMMAND, useOwnerProof, useUnlockBar } from './use-unlock'
import { useWorkLive, useWorkStatus } from './use-work'
import { changeStateText, checkText, publicText, ticketWhy, type FixText } from './words'

// One change of the code, for the owner to read and decide on: what approving it
// does, how the check ended, the files, the texts that become public, and last the
// decisions. Reading needs no unlock. What was read is what is decided on: another
// version waits until the owner asks for it, and the decisions are off till then.
//
// Every text here but the console's own is untrusted: plain text, with a mark for
// each character that would hide or turn something around.

const TICK_MS = 5_000

// ── where it stands ─────────────────────────────────────────────────────────

type Tone = 'info' | 'warn' | 'ok' | 'neutral'

/** Said above the change when there is more to say than "it waits for you". */
function Notice({
  tone,
  icon,
  kicker,
  title,
  children,
  action,
}: {
  tone: Tone
  icon: ReactNode
  kicker?: string
  title: string
  children: ReactNode
  action?: ReactNode
}) {
  return (
    <div className="gh-notice gr-notice" data-ov-tone={tone}>
      <span aria-hidden className="gh-mark">
        {icon}
      </span>
      <div className="gh-notice-body">
        {kicker ? <p className="gh-notice-kicker">{kicker}</p> : null}
        <h2 className="gh-notice-title" tabIndex={-1} data-standing>
          {title}
        </h2>
        {children}
      </div>
      {action}
    </div>
  )
}

function Held({ why }: { why: FixText }) {
  return (
    <Notice
      tone="warn"
      icon={<OctagonPause />}
      kicker={t('webGithub.heldKicker')}
      title={why.title}
    >
      <p>
        <span className="font-medium">{t('webGithub.heldEffect')}</span> {why.fix}
      </p>
      {why.setting ? <Setting name={why.setting} /> : null}
      {why.command || why.detail ? <code>{why.command ?? spelled(why.detail!)}</code> : null}
    </Notice>
  )
}

/** Why a run left no change. The time limit of a question is not that of a change. */
const failedWhy = (reason: string | null | undefined) =>
  reason === 'timed_out' ? t('webGithub.failedTimedOut') : ticketWhy(reason).why

/**
 * What leads on then. For what any run can end with, the ticket's own text speaks of a
 * mention, and a plain one asks for an answer.
 */
function failedNext(reason: string | null | undefined): string {
  switch (reason) {
    case 'timed_out':
    case 'interrupted':
      return t('webGithub.nextChangeFailed')
    case 'run_failed':
    case 'no_answer':
      return t('webGithub.failedNextLog')
    default:
      return ticketWhy(reason).next
  }
}

function PullLink({ change }: { change: WorkChange }) {
  if (!change.pull) return null
  const pull = String(change.pull.number)
  if (!githubUrl(change.pull.url)) return <>#{pull}</>
  return (
    <GitHubLink url={change.pull.url} label={t('webGithub.pullLabel', { pull })}>
      #{pull}
    </GitHubLink>
  )
}

/** Where the version on the page stands, in words, or nothing while it plainly waits. */
function Standing({ change, waits, held }: { change: WorkChange; waits: boolean; held: boolean }) {
  const title = changeStateText(change.state)
  const reason = change.stateReason
  switch (change.state) {
    case 'ready':
      if (reason) {
        const said = ticketWhy(reason)
        return (
          <Notice tone="warn" icon={<CircleX />} title={said.why}>
            <p>{said.next}</p>
          </Notice>
        )
      }
      if (change.approvalDigest) return null
      return (
        <Notice tone="warn" icon={<CircleX />} title={title}>
          <p>{t('webGithub.standTampered')}</p>
        </Notice>
      )
    case 'writing':
      return (
        <Notice tone="info" icon={<Info />} title={title}>
          <p>{t('webGithub.standWriting')}</p>
        </Notice>
      )
    case 'approved':
      return (
        <Notice tone="info" icon={<Info />} title={title}>
          <p>{held ? t('webGithub.standApprovedHeld') : t('webGithub.standApproved')}</p>
        </Notice>
      )
    case 'published':
      return (
        <Notice tone="ok" icon={<CircleCheck />} title={title}>
          <p>
            {change.pull ? (
              <>
                {t('webGithub.standPublished')} <PullLink change={change} />
              </>
            ) : null}
          </p>
        </Notice>
      )
    case 'discarded':
      return (
        <Notice tone="neutral" icon={<CircleX />} title={title}>
          <p>{t('webGithub.standDiscarded')}</p>
        </Notice>
      )
    case 'superseded':
      return (
        <Notice tone="neutral" icon={<Info />} title={title}>
          <p>{waits ? t('webGithub.standSupersededOver') : t('webGithub.standSuperseded')}</p>
        </Notice>
      )
    default:
      return (
        <Notice tone="warn" icon={<CircleX />} kicker={title} title={failedWhy(reason)}>
          <p>{failedNext(reason)}</p>
        </Notice>
      )
  }
}

/** The version on the page is not the ticket's newest any more, and it stays there. */
function Newer({ state, onShow }: { state: WorkChange['state']; onShow: () => void }) {
  const failed = state === 'failed'
  const none = failed || state === 'writing'
  const body = failed
    ? t('webGithub.newerFailed')
    : none
      ? t('webGithub.newerWriting')
      : t('webGithub.newerBody')
  return (
    <Notice
      tone="warn"
      icon={<Info />}
      title={none ? t('webGithub.newerRequest') : t('webGithub.newerTitle')}
      action={
        state === 'writing' ? null : (
          <Button variant="primary" data-newer onClick={onShow}>
            {failed ? t('webGithub.newerShowFailed') : t('webGithub.newerShow')}
          </Button>
        )
      }
    >
      <p>{body}</p>
    </Notice>
  )
}

// ── the parts ───────────────────────────────────────────────────────────────

function Fact({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div>
      <dt>{name}</dt>
      <dd>{children}</dd>
    </div>
  )
}

function Plan({
  change,
  thread,
  now,
  ahead,
  held,
  isPublic,
}: {
  change: WorkChange
  thread: string
  now: number
  /** Approving is still to come. */
  ahead: boolean
  /** Nothing can be approved for now, so nothing is promised; null while that is not known. */
  held: boolean | null
  /** Whether something of it is public; null while that is not known. */
  isPublic: string | null
}) {
  const { head, pull, commit, baseBranch } = change
  /** Nothing of it goes to GitHub any more. */
  const over = change.state === 'discarded' || change.state === 'superseded'
  let title = t('webGithub.planTitleOver')
  let lead: string | null = null
  if (ahead) {
    title = held ? t('webGithub.planTitleHeld') : t('webGithub.planTitle')
    if (held === null) lead = t('webGithub.planUnknown')
    else
      lead = pull
        ? t(held ? 'webGithub.planUpdateHeld' : 'webGithub.planUpdate', {
            pull: String(pull.number),
            thread,
          })
        : t(held ? 'webGithub.planNewHeld' : 'webGithub.planNew', {
            owner: spelled(head?.owner ?? ''),
            thread,
          })
  }
  return (
    <Section area="plan" title={title}>
      {lead ? <p className="gr-lead">{lead}</p> : null}
      <dl className="gr-facts">
        <Fact name={t('webGithub.factRepository')}>
          <GitHubLink url={`https://github.com/${change.repo}`}>
            <Shown name>{change.repo}</Shown>
          </GitHubLink>
        </Fact>
        <Fact name={t('webGithub.factIssue')}>
          <GitHubLink
            url={`https://github.com/${change.repo}/issues/${change.number}`}
            label={t('webGithub.linkThreadLabel', { thread: `#${change.number}` })}
          >
            #{change.number}
          </GitHubLink>
        </Fact>
        {baseBranch ? (
          <Fact name={t('webGithub.factInto')}>
            <code>
              <Shown name>{baseBranch}</Shown>
            </code>
          </Fact>
        ) : null}
        {head ? (
          <Fact name={t('webGithub.factBranch')}>
            <code>
              <Shown name>{`${head.owner}:${head.branch}`}</Shown>
            </code>
          </Fact>
        ) : null}
        {commit ? (
          <Fact name={t('webGithub.factCommit')}>
            <code>
              <Shown name>{commit}</Shown>
            </code>
          </Fact>
        ) : null}
        <Fact name={t('webGithub.factPull')}>
          {pull ? (
            <PullLink change={change} />
          ) : (
            t(over ? 'webGithub.pullNone' : 'webGithub.pullNew')
          )}
        </Fact>
        <Fact name={t('webGithub.factWritten')}>
          {t('webGithub.writtenIn', { run: change.attempt })}{' '}
          <When at={change.createdAt} now={now} />
        </Fact>
      </dl>
      {isPublic ? <p data-public>{isPublic}</p> : null}
      {change.note ? (
        <div className="gr-text-block">
          <h3 className="gh-label">{t('webGithub.youAsked')}</h3>
          <blockquote className="gr-quote">
            <ShownLines>{change.note}</ShownLines>
          </blockquote>
        </div>
      ) : null}
    </Section>
  )
}

/** A text for GitHub, quoted: its name stays in view as long as the text does. */
function PublicText({ name, hint, children }: { name: string; hint?: string; children: string }) {
  const id = useId()
  return (
    <div role="group" aria-labelledby={id} className="gr-text-block">
      <h3 id={id} className="gh-label">
        {name}
      </h3>
      <blockquote className="gr-quote">
        {children ? <ShownLines>{children}</ShownLines> : t('webGithub.textNone')}
      </blockquote>
      {hint ? <p className="gh-note">{hint}</p> : null}
    </div>
  )
}

/** The texts an approval makes public. A pull request that is there keeps its own. */
function Texts({ change, thread, ahead }: { change: WorkChange; thread: string; ahead: boolean }) {
  const { pull } = change
  const texts: { name: string; text: string; hint?: string }[] = [
    { name: t('webGithub.textTitle'), text: change.title ?? '' },
    { name: t('webGithub.textBody'), text: change.body ?? '' },
    {
      name: t('webGithub.textReply', { thread }),
      text: change.reply ?? '',
      hint: t('webGithub.textReplyHint'),
    },
    { name: t('webGithub.textCommit'), text: (change.commitMessage ?? '').trimEnd() },
  ]
  // An update pushes the commit and answers; it does not write these two again.
  const updates = !!pull && change.state !== 'published'
  const shown = updates ? texts.slice(2) : texts
  return (
    <Section
      area="texts"
      title={t('webGithub.textsTitle')}
      side={ahead ? <p className="gh-note">{t('webGithub.textsHint')}</p> : null}
    >
      {updates ? <p>{t('webGithub.textsKept', { pull: String(pull.number) })}</p> : null}
      {shown.map(({ name, text, hint }) => (
        <PublicText key={name} name={name} hint={hint}>
          {text}
        </PublicText>
      ))}
      {shown.some(({ text }) => hasMarks(text)) ? (
        <p className="gh-note">{t('webGithub.marksHint', { mark: 'U+200B' })}</p>
      ) : null}
    </Section>
  )
}

function Output({ checks }: { checks: WorkChangeChecks }) {
  const id = useId()
  return (
    <details className="gr-output" open={checks.state !== 'passed'}>
      <summary id={id} className="target">
        {t('webGithub.outputTitle')}
      </summary>
      {checks.outputCut ? <p className="gh-note">{t('webGithub.outputCut')}</p> : null}
      {checks.output.trim() ? (
        // Can be reached and scrolled with the keyboard.
        <pre role="group" aria-labelledby={id} tabIndex={0} className="gh-code scroll-contained">
          <ShownLines>{checks.output}</ShownLines>
        </pre>
      ) : (
        <p className="gh-note">{t('webGithub.outputEmpty')}</p>
      )}
    </details>
  )
}

function Check({ checks, now }: { checks: WorkChangeChecks | null | undefined; now: number }) {
  if (!checks) {
    return (
      <Section area="check" title={t('webGithub.checkTitle')}>
        <p className="gr-check" data-ov-tone="warn">
          <CircleX aria-hidden />
          {t('webGithub.checkNone')}
        </p>
      </Section>
    )
  }
  const passed = checks.state === 'passed'
  const Icon = passed ? CircleCheck : CircleX
  const stopped = checks.exitCode == null
  return (
    <Section area="check" title={t('webGithub.checkTitle')}>
      <div>
        <p className="gr-check" data-check={checks.state} data-ov-tone={passed ? 'ok' : 'danger'}>
          <Icon aria-hidden />
          <span>
            <span className="font-semibold">{checkText(checks.state)}</span>
            {passed || stopped ? null : `, ${t('webGithub.checkExit', { code: checks.exitCode! })}`}
          </span>
        </p>
        {checks.state === 'failed' && stopped ? <p>{t('webGithub.checkStopped')}</p> : null}
        {checks.state === 'timed_out' ? <p>{t('webGithub.checkLate')}</p> : null}
      </div>
      <p className="gr-command">
        <code>
          <Shown name>{commandLine(checks.command)}</Shown>
        </code>{' '}
        <span className="gh-note">
          {t('webGithub.checkTook', { duration: duration(checks.durationMs) })},{' '}
          <When at={checks.startedAt} now={now} />
        </span>
      </p>
      <Output checks={checks} />
    </Section>
  )
}

/** What the owner does now. Off, it says why; only what is possible can be pressed. */
function Decide({
  change,
  held,
  connected,
  ready,
  onDecide,
  onUnlock,
}: {
  change: WorkChange
  held: FixText | null
  connected: boolean
  /** It waits for a decision; else it can only be asked for again. */
  ready: boolean
  onDecide: (decision: Decision) => void
  onUnlock: () => void
}) {
  const { unproved, busy: commandRuns } = useOwnerProof()
  const why = useId()
  if (commandRuns) {
    return (
      <div>
        <p className="font-semibold">{t('webSetup.unlockBusyTitle')}</p>
        <p>{t('webSetup.unlockBusyBody')}</p>
      </div>
    )
  }
  if (unproved) {
    return (
      <>
        <p>
          {t('webGithub.unlockBody')} {t('webGithub.unlockHow')}
        </p>
        <code className="gh-command">{UNLOCK_COMMAND}</code>
        <div className="gr-actions">
          <Button variant="primary" onClick={onUnlock}>
            {t('webGithub.stopUnlock')}
          </Button>
        </div>
      </>
    )
  }
  /** *off*: it can still be reached, and says why nothing happens. */
  const button = (
    decision: Decision,
    label: string,
    variant: 'primary' | 'outline',
    off: boolean,
  ) => (
    <Button
      variant={variant}
      data-decide={decision}
      aria-disabled={off || undefined}
      aria-describedby={off ? why : undefined}
      onClick={() => (off ? undefined : onDecide(decision))}
    >
      {label}
    </Button>
  )
  const stopped = !connected || !!held
  let reason: string | null = null
  if (!connected) reason = t('webGithub.decideOffline')
  else if (held) {
    reason = t('webGithub.decideHeldShort', { why: held.title })
    // Of a run that left nothing there is nothing to discard.
    if (ready) reason += ` ${t('webGithub.decideHeldDiscard')}`
  } else if (ready && !change.approvalDigest) reason = t('webGithub.decideTampered')
  return (
    <>
      {reason ? <p id={why}>{reason}</p> : null}
      {ready && change.note ? <p>{t('webGithub.decideNote')}</p> : null}
      <div className="gr-actions">
        {ready
          ? button(
              'approve',
              change.pull ? t('webGithub.approveUpdate') : t('webGithub.approveNew'),
              'primary',
              stopped || !change.approvalDigest,
            )
          : null}
        {button('revise', t('webGithub.ask'), 'outline', stopped)}
        {ready ? button('discard', t('webGithub.discard'), 'outline', !connected) : null}
      </div>
    </>
  )
}

// ── the page ────────────────────────────────────────────────────────────────

/** Back to the ticket on the GitHub page, with the filter it was opened from. */
function BackLink({ ticketId }: { ticketId: string }) {
  const [search] = useSearchParams()
  const back = new URLSearchParams(search)
  back.delete('review')
  back.set('ticket', ticketId)
  return (
    <Link to={{ search: `?${back}` }} state={{ from: 'review' }} className="gr-back target">
      <ArrowLeft aria-hidden />
      {t('webGithub.reviewBack')}
    </Link>
  )
}

export function Review({ ticketId }: { ticketId: string }) {
  const visible = useDocumentVisible()
  const connected = useDisplayedConnection() === 'connected'
  const methods = useGatewayMethods()
  const now = useNow(TICK_MS, visible)
  useWorkLive(visible)
  const status = useWorkStatus()
  const { query, shown: change, newer, showNewest } = useReview(ticketId)

  // The last version of the ticket, and nothing of it waits: what replaced it, or its
  // own run, may have come to nothing. Then the ticket waits and it can be asked again.
  const closed = !!change && !newer && ['failed', 'superseded'].includes(change.state)
  const waits = useTicketWaits(ticketId, closed)
  const ready = !!change && !newer && change.state === 'ready'

  const version = `${change?.attempt}:${change?.commit}`
  /** A dialog belongs to the version it was opened for. Once that moved on, it is over. */
  const [deciding, setDeciding] = useState<{
    what: Decision
    about: WorkChange
    unseen: number
    over: boolean
  } | null>(null)
  if (deciding && !deciding.over) {
    const waiting = ready || (deciding.what === 'revise' && closed && waits)
    if (!waiting || movedOn(deciding.about, change)) setDeciding({ ...deciding, over: true })
  }
  /** The files of which lines were in view, each with its version. */
  const seen = useRef(new Set<string>())
  const onSeen = useCallback(
    (path: string) => void seen.current.add(`${version}:${path}`),
    [version],
  )
  const [note, setNote] = useState('')
  const unlocking = useRef(false)

  // ── the keyboard's place ──
  const root = useRef<HTMLDivElement>(null)
  /** To the first of *selectors* that is there. */
  const focusOn = useCallback((selectors: string[], block: 'start' | 'center' = 'center') => {
    const found = selectors.map((one) => root.current?.querySelector<HTMLElement>(one))
    const target = found.find((one) => one)
    target?.focus({ preventScroll: true })
    target?.scrollIntoView({ block })
  }, [])
  const focusStanding = useCallback(
    () => focusOn(['[data-newer]', '[data-standing]', '[data-area="decide"] h2', 'h2']),
    [focusOn],
  )
  // In the middle, so that the buttons under its name are in view too.
  const focusDecide = useCallback(() => focusOn(['[data-area="decide"] h2']), [focusOn])
  const focusTexts = useCallback(() => focusOn(['[data-area="texts"] h2'], 'start'), [focusOn])
  const askUnlock = useUnlockBar(focusDecide)
  /** It is on something that can go away with what the gateway says next. */
  const passing = useRef(false)
  useLayoutEffect(() => {
    if (!passing.current || document.activeElement !== document.body) return
    passing.current = false
    focusStanding()
  })
  const openedFrom = useRef<Element | null>(null)

  const hold = change ? holdOf(change, status.data) : null
  const code = errorCode(query.error)
  const current = connected && !query.isError

  const thread = change
    ? threadName(plain(change.repo), change.number, status.data?.repo ?? change.repo)
    : ''
  const dialog = deciding ? (
    <DecideDialog
      decision={deciding.what}
      change={deciding.about}
      over={deciding.over}
      held={hold}
      connected={connected}
      unseen={deciding.unseen}
      note={note}
      onNote={setNote}
      onClose={() => setDeciding(null)}
      onUnlock={() => {
        unlocking.current = true
        setDeciding(null)
        askUnlock()
      }}
      onCloseAutoFocus={(event) => {
        if (unlocking.current) return event.preventDefault()
        // Back to the button it was opened from, or to what took its place.
        if (openedFrom.current?.isConnected) return
        event.preventDefault()
        focusStanding()
      }}
    />
  ) : null
  const page = (header: ReactNode, children: ReactNode) => (
    <div
      ref={root}
      className="gr-page"
      data-review={change?.state}
      onFocus={(event) => {
        passing.current = !!event.target.closest('[data-area="decide"], [data-newer]')
      }}
      onBlur={({ target }) => {
        // Moved away by hand: what it was on is still there.
        window.setTimeout(() => {
          if (target.isConnected && document.activeElement !== target) passing.current = false
        }, 0)
      }}
    >
      <BackLink ticketId={ticketId} />
      {header}
      {children}
      {dialog}
    </div>
  )
  const plainHeader = <PageHeader title={t('webGithub.review')} />

  if ((methods && !methods.includes('work.change.get')) || code === 'METHOD_NOT_FOUND') {
    return page(
      plainHeader,
      <EmptyState
        icon={<GitPullRequest />}
        title={t('webGithub.unsupportedTitle')}
        description={t('webGithub.reviewUnsupported')}
      />,
    )
  }
  if (!change) {
    const gone = code === 'work.not_found'
    if (gone || query.data === null) {
      return page(
        plainHeader,
        <EmptyState
          icon={<GitPullRequest />}
          title={gone ? t('webGithub.reviewGoneTitle') : t('webGithub.reviewNoneTitle')}
          description={gone ? t('webGithub.reviewGoneBody') : t('webGithub.reviewNoneBody')}
        />,
      )
    }
    return page(
      plainHeader,
      query.isError ? (
        <ReadError title={t('webGithub.reviewError')} query={query} />
      ) : (
        <LoadingRegion label={t('webGithub.reviewLoading')} className="flex flex-col gap-3">
          <Skeleton className="h-9 max-w-md" />
          <Skeleton className="h-16" />
        </LoadingRegion>
      ),
    )
  }

  const { state } = change
  const read = change.commit != null
  // Nothing of it goes on any more, whatever holds changes.
  const settled = state === 'published' || state === 'discarded'
  const open = (what: Decision) => {
    unlocking.current = false
    openedFrom.current = document.activeElement
    const unseen = change.files.filter((file) => !seen.current.has(`${version}:${file.path}`))
    setDeciding({ what, about: change, unseen: unseen.length, over: false })
  }

  return page(
    <PageHeader
      title={t('webGithub.reviewTitle', { thread })}
      description={
        change.title ? (
          <bdi>
            <Shown name>{change.title}</Shown>
          </bdi>
        ) : undefined
      }
      badge={
        <>
          {ready ? (
            <>
              <Badge tone="warn" dot>
                {changeStateText(state)}
              </Badge>
              {/* Leads there; the decision itself is made after what it is about. */}
              <button type="button" onClick={focusDecide} className="gr-skip target">
                {t('webGithub.decideJump')}
              </button>
            </>
          ) : null}
          {!connected ? <StaleBadge /> : null}
        </>
      }
    />,
    <>
      {query.isError ? <ReadError title={t('webGithub.reviewError')} query={query} /> : null}
      <div role="status" className="gr-standing" data-newer-there={newer ? true : undefined}>
        {newer ? (
          <Newer
            state={newer.state}
            onShow={() => {
              passing.current = false
              showNewest()
              document.getElementById('main-content')?.scrollTo?.({ top: 0 })
              // Once it is on the page.
              window.setTimeout(() => focusOn(['[data-standing]', 'h2']), 0)
            }}
          />
        ) : (
          <>
            {hold && !settled ? <Held why={hold} /> : null}
            <Standing change={change} waits={waits} held={hold !== null} />
          </>
        )}
      </div>
      {read ? (
        <>
          <Plan
            change={change}
            thread={thread}
            now={now}
            ahead={ready}
            held={status.data ? hold !== null : null}
            isPublic={current && !newer ? publicText(change) : null}
          />
          <Check checks={change.checks} now={now} />
          <Files key={version} change={change} onSeen={onSeen} onSkip={focusTexts} />
          <Texts change={change} thread={thread} ahead={ready && !!status.data && !hold} />
        </>
      ) : null}
      {newer ? (
        <Section area="decide" title={t('webGithub.decideTitle')}>
          <p>{t('webGithub.decideOff')}</p>
        </Section>
      ) : ready || (closed && waits) ? (
        <Section area="decide" title={t('webGithub.decideTitle')}>
          <Decide
            change={change}
            held={hold}
            connected={connected}
            ready={ready}
            onDecide={open}
            onUnlock={askUnlock}
          />
        </Section>
      ) : null}
    </>,
  )
}
