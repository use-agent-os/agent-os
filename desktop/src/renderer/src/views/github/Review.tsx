import './review.css'
import {
  ArrowLeft,
  CircleCheck,
  CircleX,
  GitPullRequest,
  Info,
  OctagonPause,
  type LucideIcon,
} from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { useContext, useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router'
import { t as tShared } from '@/i18n'
import '@/i18n/en/webGithub'
import { useGatewayMethods, usePageVisible } from '@/lib/gateway-methods'
import { errorCode, plain, threadName } from '@/lib/github/logic'
import { hasMarks, Shown, ShownLines, spelled } from '@/lib/github/marks'
import { useOwnerProof } from '@/lib/github/owner-proof'
import {
  commandLine,
  duration,
  failedNext,
  failedWhy,
  holdOf,
  noPullText,
  offersOf,
  planText,
  publicNow,
  publicTexts,
  type Offer,
} from '@/lib/github/review-logic'
import { useDeciding, type Decision } from '@/lib/github/use-deciding'
import { changeKey, useReview } from '@/lib/github/use-review'
import { useSlow } from '@/lib/github/use-slow'
import { useWorkLive, useWorkStatus } from '@/lib/github/use-work'
import { changeStateText, checkText, ticketWhy, type FixText } from '@/lib/github/words'
import type { WorkChange, WorkChangeChecks } from '@/lib/protocol/work_change.generated'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'
import { useNow } from '~/lib/use-now'
import { Banner, CommandChip, LinkButton, StateScreen, Wait } from '~/views/workspace/parts'
import { DecideDialog } from './DecideDialog'
import { Locked } from './owner'
import { GitHubLink, ReadError, Setting, When } from './parts'
import { Files } from './ReviewFiles'
import { SourceTrouble, Title, unreadableState } from './states'
import { useReadAgain } from './use-github-sync'
import { HadKeyboard, useGoOn } from './use-hand-over'

// One change of the code, for the owner to read and decide on, in the order it is read:
// what approving does, the check, the files, the texts that become public, the decision.
// What was read is what is decided on: another version waits until it is asked for, and
// the decisions are off till then. The rules are those of `@/lib/github`.
//
// Every text here but the app's own is untrusted: plain text, with a mark for each
// character that would hide or turn something around, and drawn as a quote.

const TICK_MS = 5_000

function Section({
  area,
  title,
  side,
  children,
}: {
  area: string
  title: string
  side?: ReactNode
  children: ReactNode
}) {
  const id = useId()
  return (
    <section aria-labelledby={id} data-area={area} className="ghr-section">
      <header className="ghr-section__head">
        <h2 id={id} tabIndex={-1} className="ghv-heading">
          {title}
        </h2>
        {side}
      </header>
      {children}
    </section>
  )
}

// ── where it stands ─────────────────────────────────────────────────────────

/** Said above the change when there is more to say than "it waits for you". */
function Notice({
  tone,
  icon: Icon,
  kicker,
  title,
  children,
}: {
  tone: 'info' | 'warn' | 'ok' | 'neutral'
  icon: LucideIcon
  kicker?: string
  title: string
  children: ReactNode
}) {
  return (
    <div className="ghv-trouble" data-tone={tone}>
      <span className="ghv-trouble__mark" aria-hidden>
        <Icon size={16} strokeWidth={1.75} />
      </span>
      <div className="ghv-trouble__body">
        {kicker ? <p className="ghv-trouble__kicker">{kicker}</p> : null}
        <h2 className="ghv-trouble__title" tabIndex={-1} data-standing>
          {title}
        </h2>
        {children}
      </div>
    </div>
  )
}

function Held({ why }: { why: FixText }) {
  return (
    <Notice
      tone="warn"
      icon={OctagonPause}
      kicker={tShared('webGithub.heldKicker')}
      title={why.title}
    >
      <p>
        <strong>{tShared('webGithub.heldEffect')}</strong> {why.fix}
      </p>
      {why.setting ? <Setting name={why.setting} /> : null}
      {why.command ? <CommandChip command={why.command} /> : null}
      {why.detail ? <code>{spelled(why.detail)}</code> : null}
    </Notice>
  )
}

function PullLink({ pull }: { pull: NonNullable<WorkChange['pull']> }) {
  const label = tShared('webGithub.pullLabel', { pull: String(pull.number) })
  return (
    <GitHubLink url={pull.url} label={label}>
      #{pull.number}
    </GitHubLink>
  )
}

/** Where the version on the page stands, in words, or nothing while it plainly waits. */
function Standing({ change, waits, held }: { change: WorkChange; waits: boolean; held: boolean }) {
  const title = changeStateText(change.state)
  const reason = change.stateReason
  switch (change.state) {
    case 'ready': {
      if (!reason && change.approvalDigest) return null
      const said = reason ? ticketWhy(reason) : null
      return (
        <Notice tone="warn" icon={CircleX} title={said?.why ?? title}>
          <p>{said?.next ?? tShared('webGithub.standTampered')}</p>
        </Notice>
      )
    }
    case 'writing':
      return (
        <Notice tone="info" icon={Info} title={title}>
          <p>{tShared('webGithub.standWriting')}</p>
        </Notice>
      )
    case 'approved':
      return (
        <Notice tone="info" icon={Info} title={title}>
          <p>{tShared(held ? 'webGithub.standApprovedHeld' : 'webGithub.standApproved')}</p>
        </Notice>
      )
    case 'published':
      return (
        <Notice tone="ok" icon={CircleCheck} title={title}>
          {change.pull ? (
            <p>
              {tShared('webGithub.standPublished')} <PullLink pull={change.pull} />
            </p>
          ) : null}
        </Notice>
      )
    case 'discarded':
      return (
        <Notice tone="neutral" icon={CircleX} title={title}>
          <p>{tShared('webGithub.standDiscarded')}</p>
        </Notice>
      )
    case 'superseded':
      return (
        <Notice tone="neutral" icon={Info} title={title}>
          <p>{tShared(waits ? 'webGithub.standSupersededOver' : 'webGithub.standSuperseded')}</p>
        </Notice>
      )
    default:
      return (
        <Notice tone="warn" icon={CircleX} kicker={title} title={failedWhy(reason)}>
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
    ? 'webGithub.newerFailed'
    : none
      ? 'webGithub.newerWriting'
      : 'webGithub.newerBody'
  return (
    <Notice
      tone="warn"
      icon={Info}
      title={tShared(none ? 'webGithub.newerRequest' : 'webGithub.newerTitle')}
    >
      <p>{tShared(body)}</p>
      {state === 'writing' ? null : (
        <Button variant="primary" data-newer onClick={onShow}>
          {tShared(failed ? 'webGithub.newerShowFailed' : 'webGithub.newerShow')}
        </Button>
      )}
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

const Code = ({ children }: { children: string }) => (
  <code>
    <Shown name>{children}</Shown>
  </code>
)

/** Somebody else's words: quoted, with their name on top for as long as they are in view. */
function Quote({ name, hint, children }: { name: string; hint?: string; children: string }) {
  const id = useId()
  return (
    <div role="group" aria-labelledby={id} className="ghr-text-block">
      <h3 id={id} className="ghr-text-block__name">
        {name}
      </h3>
      <blockquote className="ghr-quote">
        {children ? <ShownLines>{children}</ShownLines> : tShared('webGithub.textNone')}
      </blockquote>
      {hint ? <p className="ghv-note">{hint}</p> : null}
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
  const { repo, number, head, pull, commit, baseBranch } = change
  const { title, lead } = planText(change, thread, { ahead, held })
  return (
    <Section area="plan" title={title}>
      {lead ? <p className="ghr-prose">{lead}</p> : null}
      <dl className="ghr-facts">
        <Fact name={tShared('webGithub.factRepository')}>
          <GitHubLink url={`https://github.com/${repo}`}>
            <Shown name>{repo}</Shown>
          </GitHubLink>
        </Fact>
        <Fact name={tShared('webGithub.factIssue')}>
          <GitHubLink
            url={`https://github.com/${repo}/issues/${number}`}
            label={tShared('webGithub.linkThreadLabel', { thread: `#${number}` })}
          >
            #{number}
          </GitHubLink>
        </Fact>
        {baseBranch ? (
          <Fact name={tShared('webGithub.factInto')}>
            <Code>{baseBranch}</Code>
          </Fact>
        ) : null}
        {head ? (
          <Fact name={tShared('webGithub.factBranch')}>
            <Code>{`${head.owner}:${head.branch}`}</Code>
          </Fact>
        ) : null}
        {commit ? (
          <Fact name={tShared('webGithub.factCommit')}>
            <Code>{commit}</Code>
          </Fact>
        ) : null}
        <Fact name={tShared('webGithub.factPull')}>
          {pull ? <PullLink pull={pull} /> : noPullText(change)}
        </Fact>
        <Fact name={tShared('webGithub.factWritten')}>
          {tShared('webGithub.writtenIn', { run: change.attempt })}{' '}
          <When at={change.createdAt} now={now} />
        </Fact>
      </dl>
      {isPublic ? (
        <p data-public className="ghr-prose">
          {isPublic}
        </p>
      ) : null}
      {change.note ? <Quote name={tShared('webGithub.youAsked')}>{change.note}</Quote> : null}
    </Section>
  )
}

function Check({ checks, now }: { checks: WorkChangeChecks | null | undefined; now: number }) {
  const outputId = useId()
  const title = tShared('webGithub.checkTitle')
  if (!checks) {
    return (
      <Section area="check" title={title}>
        <p className="ghr-check" data-tone="danger">
          <CircleX size={16} strokeWidth={1.75} aria-hidden />
          <strong>{tShared('webGithub.checkNone')}</strong>
        </p>
      </Section>
    )
  }
  const passed = checks.state === 'passed'
  const Icon = passed ? CircleCheck : CircleX
  const { exitCode } = checks
  return (
    <Section area="check" title={title}>
      <p className="ghr-check" data-check={checks.state} data-tone={passed ? 'ok' : 'danger'}>
        <Icon size={16} strokeWidth={1.75} aria-hidden />
        <span>
          <strong>{checkText(checks.state)}</strong>
          {passed || exitCode == null
            ? null
            : `, ${tShared('webGithub.checkExit', { code: exitCode })}`}
        </span>
      </p>
      {checks.state === 'failed' && exitCode == null ? (
        <p>{tShared('webGithub.checkStopped')}</p>
      ) : null}
      {checks.state === 'timed_out' ? <p>{tShared('webGithub.checkLate')}</p> : null}
      <p className="ghr-command">
        <Code>{commandLine(checks.command)}</Code>{' '}
        <span className="ghv-note">
          {tShared('webGithub.checkTook', { duration: duration(checks.durationMs) })},{' '}
          <When at={checks.startedAt} now={now} />
        </span>
      </p>
      <details className="ghr-output" open={!passed}>
        <summary id={outputId}>{tShared('webGithub.outputTitle')}</summary>
        {checks.outputCut ? <p className="ghv-note">{tShared('webGithub.outputCut')}</p> : null}
        {checks.output.trim() ? (
          // Can be reached and scrolled with the keyboard.
          <pre role="group" aria-labelledby={outputId} tabIndex={0}>
            <ShownLines>{checks.output}</ShownLines>
          </pre>
        ) : (
          <p className="ghv-note">{tShared('webGithub.outputEmpty')}</p>
        )}
      </details>
    </Section>
  )
}

/** The texts an approval makes public. A pull request that is there keeps its own. */
function Texts({ change, thread, ahead }: { change: WorkChange; thread: string; ahead: boolean }) {
  const { kept, texts } = publicTexts(change, thread)
  return (
    <Section
      area="texts"
      title={tShared('webGithub.textsTitle')}
      side={ahead ? <p className="ghv-note">{tShared('webGithub.textsHint')}</p> : null}
    >
      {kept ? <p>{kept}</p> : null}
      {texts.map(({ name, text, hint }) => (
        <Quote key={name} name={name} hint={hint}>
          {text}
        </Quote>
      ))}
      {texts.some(({ text }) => hasMarks(text)) ? (
        <p className="ghv-note ghr-prose">{tShared('webGithub.marksHint', { mark: 'U+200B' })}</p>
      ) : null}
    </Section>
  )
}

/** What the owner does now. Off, it says why; only what is possible can be pressed. */
function Decide({
  change,
  held,
  connected,
  checking,
  ready,
  onDecide,
}: {
  change: WorkChange
  held: FixText | null
  /** To the gateway this is about. */
  connected: boolean
  /** To a gateway, and it is not known yet what it says about this. */
  checking: boolean
  /** It waits for a decision; else it can only be asked for again. */
  ready: boolean
  onDecide: (decision: Decision) => void
}) {
  const { unproved } = useOwnerProof()
  const id = useId()
  if (unproved) {
    // Whether anybody could decide now: where not, no other place helps either.
    const { revise, discard, why } = offersOf(change, { ready, held, connected: true })
    return revise === 'on' || discard === 'on' ? <Locked to="decide" /> : <p>{why}</p>
  }
  const { approve, revise, discard, why } = offersOf(change, { ready, held, connected })
  /** *off*: it can still be reached, and says why nothing happens. */
  const button = (what: Decision, label: string, offer: Offer) => {
    if (!offer) return null
    const off = offer === 'off'
    return (
      <Button
        variant={what === 'approve' ? 'primary' : 'secondary'}
        data-decide={what}
        aria-disabled={off || undefined}
        aria-describedby={off ? id : undefined}
        onClick={() => (off ? undefined : onDecide(what))}
      >
        {label}
      </Button>
    )
  }
  return (
    <>
      {why ? <p id={id}>{checking ? t('github.decide.checking') : why}</p> : null}
      {ready && change.note ? <p className="ghr-prose">{tShared('webGithub.decideNote')}</p> : null}
      <div className="ghr-actions">
        {button(
          'approve',
          tShared(change.pull ? 'webGithub.approveUpdate' : 'webGithub.approveNew'),
          approve,
        )}
        {button('revise', tShared('webGithub.ask'), revise)}
        {button('discard', tShared('webGithub.discard'), discard)}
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
    <Link to={{ search: `?${back}` }} className="ghv-link ghr-back">
      <ArrowLeft size={14} strokeWidth={1.75} aria-hidden />
      {tShared('webGithub.reviewBack')}
    </Link>
  )
}

export function Review({
  ticketId,
  connected,
  checking,
}: {
  ticketId: string
  connected: boolean
  /** Connected again, and it is not known yet whether to the change's gateway. */
  checking: boolean
}) {
  // What is on the page may be another gateway's while that is being checked, and is old
  // until the change was read again over this connection.
  const readAgain = useReadAgain(changeKey(ticketId))
  const current = connected && !checking && readAgain
  const late = useSlow(connected && checking)
  const visible = usePageVisible()
  const now = useNow(visible ? TICK_MS : 0)
  const methods = useGatewayMethods()
  const proof = useOwnerProof()
  useWorkLive(visible)
  const status = useWorkStatus()
  const { query, shown: change, newer, showNewest } = useReview(ticketId)
  const unanswered = useSlow(connected && !checking && !!change && !readAgain)
  const queryClient = useQueryClient()
  const { ready, waits, version, onSeen, deciding, openDialog, closeDialog } = useDeciding(
    ticketId,
    change,
    newer,
  )
  const [note, setNote] = useState('')

  // ── the keyboard's place ──
  const root = useRef<HTMLDivElement>(null)
  const had = useContext(HadKeyboard)
  const toTop = useRef(true)
  useEffect(() => {
    // A page of its own starts at its top, and so does another version of the change.
    if (!toTop.current) return
    toTop.current = false
    root.current?.closest('main')?.scrollTo?.({ top: 0 })
    if (had.current) root.current?.querySelector('h1')?.focus({ preventScroll: true })
  })
  const find = (selector: string) => root.current?.querySelector<HTMLElement>(selector)
  useGoOn(!!newer && newer.state !== 'writing', () => find('[data-standing]') ?? find('h1'))
  useGoOn(query.isError || unanswered, () => find('h1'))
  /** To *selector*, with what stands around it in view as well. */
  const goTo = (selector: string) => {
    const target = find(selector)
    target?.focus({ preventScroll: true })
    target?.scrollIntoView?.({ block: 'center' })
    return !!target
  }
  // To its name: the buttons are the next things after it.
  const focusDecide = () => goTo('[data-area="decide"] h2')
  // The buttons, and the dialog that one of them opened, can go with what the gateway says
  // next. The keyboard goes on at what the page says about it.
  const inDecision = useRef(false)
  useEffect(() => {
    if (deciding || !inDecision.current || !had.current) return
    if (document.activeElement !== document.body) return
    inDecision.current = false
    if (!goTo('[data-newer]') && !goTo('[data-standing]')) focusDecide()
  })

  const unreadable = unreadableState(status, proof.busy, connected)
  if (unreadable) return unreadable

  const hold = change ? holdOf(change, status.data) : null
  const thread = change
    ? threadName(plain(change.repo), change.number, status.data?.repo ?? change.repo)
    : ''
  const code = errorCode(query.error)

  let content: ReactNode
  if ((methods && !methods.includes('work.change.get')) || code === 'METHOD_NOT_FOUND') {
    content = (
      <StateScreen
        icon={GitPullRequest}
        title={tShared('webGithub.unsupportedTitle')}
        body={tShared('webGithub.reviewUnsupported')}
      />
    )
  } else if (change) {
    // Nothing of it goes on any more, whatever holds changes.
    const settled = change.state === 'published' || change.state === 'discarded'
    const read = change.commit != null
    content = (
      <>
        {query.isError ? (
          <ReadError title={tShared('webGithub.reviewError')} query={query} />
        ) : unanswered ? (
          <Banner
            tone="warn"
            text={t('github.check.late')}
            rest={t('github.check.late.rest.change')}
            action={{
              label: t('github.tryAgain'),
              // Over the request that nobody answers.
              onClick: () =>
                void queryClient
                  .cancelQueries({ queryKey: changeKey(ticketId) })
                  .then(() => query.refetch()),
            }}
          />
        ) : null}
        <div role="status" className="ghr-standing" data-newer-there={newer ? true : undefined}>
          {newer ? (
            <Newer
              state={newer.state}
              onShow={() => {
                toTop.current = true
                showNewest()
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
              isPublic={publicNow(change, { current: current && !query.isError, newer })}
            />
            <Check checks={change.checks} now={now} />
            <Files
              key={version}
              change={change}
              onSeen={onSeen}
              onSkip={() => {
                const texts = find('[data-area="texts"] h2')
                texts?.focus({ preventScroll: true })
                texts?.scrollIntoView?.({ block: 'start' })
              }}
            />
            <Texts change={change} thread={thread} ahead={ready && !!status.data && !hold} />
          </>
        ) : null}
        {newer || ready || waits ? (
          <Section area="decide" title={tShared('webGithub.decideTitle')}>
            {newer ? (
              <p>{tShared('webGithub.decideOff')}</p>
            ) : (
              <Decide
                change={change}
                held={hold}
                connected={current}
                checking={connected && !current}
                ready={ready}
                onDecide={openDialog}
              />
            )}
          </Section>
        ) : null}
      </>
    )
  } else if (code === 'work.not_found' || query.data === null) {
    const gone = code === 'work.not_found'
    content = (
      <StateScreen
        icon={GitPullRequest}
        title={tShared(gone ? 'webGithub.reviewGoneTitle' : 'webGithub.reviewNoneTitle')}
        body={tShared(gone ? 'webGithub.reviewGoneBody' : 'webGithub.reviewNoneBody')}
      />
    )
  } else if (query.isError) {
    content = <ReadError title={tShared('webGithub.reviewError')} query={query} />
  } else {
    content = <Wait label={tShared('webGithub.reviewLoading')} />
  }

  return (
    <div
      ref={root}
      className="ghv ghr"
      data-review={change?.state}
      data-selectable
      onFocus={({ target }) => {
        inDecision.current = !!target.closest('[data-area="decide"], .ghv-alert')
      }}
    >
      <BackLink ticketId={ticketId} />
      <header className="ghv-head">
        <div className="ghv-head__text">
          <Title>
            {change ? tShared('webGithub.reviewTitle', { thread }) : tShared('webGithub.review')}
          </Title>
        </div>
        <div className="ghv-head__state" role="status">
          {ready ? (
            <span className="mac-chip" data-tone="warn">
              {changeStateText('ready')}
            </span>
          ) : null}
          {connected && (current || !change) ? null : (
            <span className="mac-chip">
              {t(connected ? 'github.lastKnown' : 'github.notConnected')}
            </span>
          )}
        </div>
        {/* Leads there; the decision itself is made after what it is about. */}
        {ready ? (
          <LinkButton onClick={focusDecide}>{tShared('webGithub.decideJump')}</LinkButton>
        ) : null}
      </header>
      {change?.title ? (
        <blockquote className="ghr-quote ghr-title">
          <bdi>
            <Shown name>{change.title}</Shown>
          </bdi>
        </blockquote>
      ) : null}
      <SourceTrouble
        status={status}
        checking={checking}
        late={late}
        rest={t('github.check.late.rest.change')}
      />
      {content}
      {deciding ? (
        <DecideDialog
          deciding={deciding}
          thread={thread}
          held={hold}
          checking={!current}
          note={note}
          onNote={setNote}
          onClose={closeDialog}
        />
      ) : null}
    </div>
  )
}
