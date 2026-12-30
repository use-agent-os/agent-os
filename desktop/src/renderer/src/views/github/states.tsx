import { useQueryClient } from '@tanstack/react-query'
import { GitPullRequest, TriangleAlert, Unplug } from 'lucide-react'
import { useRef, type ReactNode } from 'react'
import { t as tShared } from '@/i18n'
import '@/i18n/en/webGithub'
import { errorCode, readErrorText } from '@/lib/github/logic'
import { WORK_KEYS, type useWorkStatus } from '@/lib/github/use-work'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'
import { Banner, StateScreen, Wait } from '~/views/workspace/parts'
import { CommandWasRunning } from './owner'
import { ReadError } from './parts'
import { useGoOn, useHandOver } from './use-hand-over'

// What stands in place of a page of GitHub work while it cannot be read, its heading, and
// the strip that says why its state is not known.

type StatusQuery = ReturnType<typeof useWorkStatus>

/** A state of the whole page, in the middle of it. */
export function Whole({ children }: { children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null)
  useHandOver(box, 'button')
  return (
    <div ref={box} tabIndex={-1} className="ghv-whole">
      {children}
    </div>
  )
}

export const Connecting = () => <Wait label={t('github.connecting')} />

export const Lost = () => (
  <StateScreen icon={Unplug} title={t('workspace.offline.lost')} body={t('github.offline.body')} />
)

export const NotOffered = () => (
  <StateScreen
    icon={GitPullRequest}
    title={tShared('webGithub.unsupportedTitle')}
    body={tShared('webGithub.unsupportedBody')}
  />
)

/** The heading, which has the keyboard after another state of the page gave way. */
export function Title({
  handOver = true,
  children,
}: {
  /** Not where the keyboard has a better place to go on at. */
  handOver?: boolean
  children: ReactNode
}) {
  const heading = useRef<HTMLHeadingElement>(null)
  useHandOver(heading, undefined, handOver)
  return (
    <h1 ref={heading} tabIndex={-1}>
      {children}
    </h1>
  )
}

const detailsVia = (error: unknown) =>
  (error as { details?: { via?: unknown } } | null)?.details?.via

/**
 * The state of the whole page when *status* says that nothing can be read, or null.
 * *refused*: the gateway takes the app for an agent's.
 */
export function unreadableState(
  status: StatusQuery,
  refused: boolean,
  connected: boolean,
): ReactNode {
  const code = errorCode(status.error)
  if (code === 'METHOD_NOT_FOUND') {
    return (
      <Whole>
        <NotOffered />
      </Whole>
    )
  }
  // The gateway takes the app for an agent's until it connects again, and refuses
  // every read: one reason with one way out, instead of the same refusal four times.
  if (refused || (code === 'work.operator_required' && detailsVia(status.error) === 'window')) {
    return (
      <Whole>
        <CommandWasRunning />
      </Whole>
    )
  }
  if (!status.data && !connected) {
    return (
      <Whole>
        <Lost />
      </Whole>
    )
  }
  // Refused or not running at all: every other read would say the same.
  if (code && !status.data) {
    return (
      <Whole>
        <StateScreen
          icon={TriangleAlert}
          tone="danger"
          title={tShared('webGithub.sourceError')}
          body={readErrorText(status.error)}
          actions={
            <Button
              aria-disabled={status.isFetching || undefined}
              onClick={() => (status.isFetching ? undefined : void status.refetch())}
            >
              {t('github.tryAgain')}
            </Button>
          }
        />
      </Whole>
    )
  }
  return null
}

/** Why the state of GitHub work is not known; *rest*: what that means for the page. */
export function SourceTrouble({
  status,
  checking,
  late,
  rest,
}: {
  status: StatusQuery
  /** Connected again, and it is not known yet whether to the same gateway. */
  checking: boolean
  /** That takes longer than one waits. */
  late: boolean
  rest: string
}) {
  const queryClient = useQueryClient()
  const strip = status.isError || (checking && late)
  useGoOn(strip, () => document.querySelector<HTMLElement>('.ghv h1'))
  // Over a request that is on its way as well: it may never be answered, and without an
  // earlier answer a second one would only wait for the first.
  const askAgain = async () => {
    await queryClient.cancelQueries({ queryKey: WORK_KEYS.source })
    void status.refetch()
  }
  return checking && strip ? (
    <Banner
      tone="warn"
      text={status.isError ? `${tShared('webGithub.sourceError')}.` : t('github.check.late')}
      rest={status.isError ? readErrorText(status.error) : status.data ? rest : undefined}
      action={{ label: t('github.tryAgain'), onClick: () => void askAgain() }}
    />
  ) : status.isError ? (
    <ReadError title={tShared('webGithub.sourceError')} query={status} />
  ) : null
}
