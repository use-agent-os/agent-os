import { TriangleAlert } from 'lucide-react'
import { useId, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import { t as tShared, tPlural } from '@/i18n'
import '@/i18n/en/webGithub'
import { Shown } from '@/lib/github/marks'
import { checkWarning, discardText } from '@/lib/github/review-logic'
import type { Deciding } from '@/lib/github/use-deciding'
import { MAX_NOTE, useSendDecision } from '@/lib/github/use-send-decision'
import { flagText, publicText, type FixText } from '@/lib/github/words'
import type { WorkChange } from '@/lib/protocol/work_change.generated'
import { useConnection } from '@/stores/connection'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'
import { useTouchIdPrompt } from '~/lib/biometric-gate'
import { Alert } from './Alert'
import { LOCKED_TITLE, LockedHelp, ReconnectButton } from './owner'
import { promptOf, useConfirmApproval } from './send-decision'

// A decision on a change, asked once more. What it is about, what is sent and when it is
// over is decided in `@/lib/github/use-send-decision`; this draws it.

/** Files that are named in the confirmation; there can be a hundred. */
const NAMED = 5

function Warning({ children }: { children: ReactNode }) {
  return (
    <div className="ghr-warning">
      <TriangleAlert size={14} strokeWidth={1.75} aria-hidden />
      <div>{children}</div>
    </div>
  )
}

/** Text of somebody else, one line of it. */
const Code = ({ children }: { children: string }) => (
  <code>
    <Shown name>{children}</Shown>
  </code>
)

/** Where an approval sends the commit, and which one: what this Mac signs says the same. */
function Target({ change }: { change: WorkChange }) {
  const { repo, baseBranch, head, commit, pull, approvalDigest } = change
  const facts: [string, ReactNode][] = [
    [tShared('webGithub.factRepository'), <Code key="repo">{repo}</Code>],
    [tShared('webGithub.factInto'), <Code key="into">{baseBranch ?? ''}</Code>],
    [
      tShared('webGithub.factBranch'),
      <Code key="branch">{head ? `${head.owner}:${head.branch}` : ''}</Code>,
    ],
    [tShared('webGithub.factPull'), pull ? `#${pull.number}` : tShared('webGithub.pullNew')],
    [tShared('webGithub.factCommit'), <Code key="commit">{commit ?? ''}</Code>],
    [tShared('webGithub.factDigest'), <Code key="digest">{approvalDigest ?? ''}</Code>],
  ]
  return (
    <dl className="ghr-facts">
      {facts.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
}

/** The files that make something run by itself, by name: a closed one was easily missed. */
function Automation({ change }: { change: WorkChange }) {
  const files = change.files.filter((file) => file.flags.includes('automation'))
  if (!files.length) return null
  return (
    <Warning>
      <p>{flagText('automation')}:</p>
      <ul role="list">
        {files.slice(0, NAMED).map((file) => (
          <li key={file.path}>
            <Code>{file.path}</Code>
          </li>
        ))}
        {files.length > NAMED ? (
          <li>{tShared('webGithub.confirmMore', { count: files.length - NAMED })}</li>
        ) : null}
      </ul>
    </Warning>
  )
}

export function DecideDialog({
  deciding,
  thread,
  held,
  checking,
  note,
  onNote,
  onClose,
}: {
  /** Which decision, and the version it was opened for, as it was then. */
  deciding: Deciding
  thread: string
  /** Why nothing can be started now. */
  held: FixText | null
  /** The change was not read over this connection yet, or not from its own gateway. */
  checking: boolean
  /** The owner's words so far. The page keeps them while this is closed. */
  note: string
  onNote: Dispatch<SetStateAction<string>>
  onClose: () => void
}) {
  const { what: decision, about: change, over, unseen } = deciding
  // The connection as it is, without the page's patience: nothing is sent into the void.
  const up = useConnection((s) => s.state === 'connected')
  const confirm = useConfirmApproval()
  const {
    unproved,
    commandRuns,
    busy,
    asking,
    slow,
    refusal,
    unsure,
    ended,
    stopped,
    length,
    tooLong,
    empty,
    decide,
    leave,
  } = useSendDecision({
    ...{ decision, change, thread, over, held, note, onNote, onClose, confirm },
    connected: up && !checking,
  })
  const prompted = useTouchIdPrompt((s) => s.key) === promptOf(change.ticketId)
  const ids = { note: useId(), count: useId() }
  // Nothing was sent while the owner is asked, so leaving is a plain no.
  const locked = busy && !slow && !asking

  let title: string
  let body: ReactNode
  /** The button that sends it: its words, now and while it is on the way. */
  let send: { label: string; working: string; danger?: boolean; off?: boolean } | null = null
  let leaving = tShared('webGithub.stopClose')
  const nothing = unsure ? null : <p>{tShared('webGithub.unlockNothing')}</p>
  if (ended) {
    title = tShared('webGithub.overTitle')
    body = refusal || unsure ? null : <p>{tShared('webGithub.overBody')}</p>
  } else if (commandRuns) {
    title = t('github.busy.title')
    body = (
      <>
        {nothing}
        <p>{t('github.busy.body')}</p>
      </>
    )
  } else if (unproved) {
    title = t(LOCKED_TITLE.decide)
    body = (
      <>
        {nothing}
        <LockedHelp to="decide" onLeave={leave} />
      </>
    )
  } else if (decision === 'approve') {
    const warning = checkWarning(change.checks)
    title = change.pull
      ? tShared('webGithub.approveTitleUpdate', { pull: String(change.pull.number) })
      : tShared('webGithub.approveTitleNew')
    body = (
      <>
        {warning ? (
          <Warning>
            <p>{warning}</p>
          </Warning>
        ) : null}
        <Automation change={change} />
        {unseen ? (
          <Warning>
            <p>{tPlural('webGithub.confirmUnseen', unseen)}</p>
          </Warning>
        ) : null}
        <Target change={change} />
        <p>{tShared('webGithub.approveBody')}</p>
        <p>
          <strong>{tShared('webGithub.approveFinal')}</strong>{' '}
          {tShared('webGithub.approveFinalWhy')}
        </p>
      </>
    )
    leaving = tShared('webGithub.approveCancel')
    send = {
      label: tShared(warning ? 'webGithub.approveAnyway' : 'webGithub.approveConfirm'),
      working: prompted ? t('trading.touchId.prompting') : tShared('webGithub.approveWorking'),
    }
  } else if (decision === 'discard') {
    title = tShared('webGithub.discardTitle')
    body = (
      <>
        <p>{discardText(change, { ahead: true })}</p>
        <p>{publicText(change)}</p>
      </>
    )
    leaving = tShared('webGithub.discardCancel')
    send = {
      label: tShared('webGithub.discardConfirm'),
      working: tShared('webGithub.discardWorking'),
      danger: true,
    }
  } else {
    title = tShared('webGithub.askTitle')
    body = (
      <>
        <p>
          {tShared(change.state === 'ready' ? 'webGithub.askBody' : 'webGithub.askBodyOver')}{' '}
          {publicText(change)}
        </p>
        <p>
          <strong>{tShared('webGithub.askPrivate')}</strong>
        </p>
      </>
    )
    leaving = tShared('webGithub.askCancel')
    send = {
      label: tShared('webGithub.askSend'),
      working: tShared('webGithub.askWorking'),
      off: empty || tooLong,
    }
  }
  const asks = decision === 'revise' && !ended && !unproved
  if (stopped && send) {
    // It says nothing about what would happen: what the page knows may be old by now.
    body = <p>{up && checking ? t('github.decide.checking') : stopped}</p>
    leaving = tShared('webGithub.stopClose')
    send = null
  }

  return (
    <Alert
      title={title}
      body={body}
      locked={locked}
      onClose={leave}
      actions={
        <>
          {/* First, so the dialog opens on it: Return must not decide anything. */}
          <Button
            aria-disabled={locked || undefined}
            onClick={() => (locked ? undefined : leave())}
          >
            {slow ? tShared('webGithub.stopClose') : leaving}
          </Button>
          {send ? (
            <Button
              variant={send.danger ? 'danger' : 'primary'}
              aria-disabled={busy || send.off || undefined}
              onClick={(event) => void decide(event)}
            >
              {busy ? send.working : send.label}
            </Button>
          ) : commandRuns && !ended ? (
            <ReconnectButton onPress={leave} />
          ) : null}
        </>
      }
    >
      {asks ? (
        <div className="ghr-ask">
          <label htmlFor={ids.note}>{tShared('webGithub.askField')}</label>
          <textarea
            id={ids.note}
            rows={5}
            className="mac-textarea"
            value={note}
            readOnly={busy}
            aria-invalid={tooLong || undefined}
            aria-describedby={tooLong ? ids.count : undefined}
            onChange={(event) => onNote(event.target.value)}
          />
          {tooLong ? (
            <p id={ids.count} role="alert" className="ghv-alert__failure">
              {tShared('webGithub.askTooLong', { max: MAX_NOTE, count: length })}
            </p>
          ) : null}
        </div>
      ) : null}
      {refusal ? (
        <p role="alert" className="ghv-alert__failure">
          {refusal.text}
        </p>
      ) : null}
      {slow ? (
        <p role="status" className="ghv-alert__failure">
          {tShared('webGithub.decideSlow')}
        </p>
      ) : null}
    </Alert>
  )
}
