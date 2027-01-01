import { ArrowDown } from 'lucide-react'
import { useCallback, useContext, useEffect, useRef, useState } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webChat'
import { Button } from '@/web/components/ui/button'
import { ErrorState } from '@/web/components/ui/states'
import { useAgents } from '@/web/shell/session-data'
import { ReaderContext, useEntrance } from '@/web/motion/motion-state'
import { agentOfSessionKey } from '@/web/shell/session-url'
import { useCreated } from '@/web/shell/use-destination'
import { EmptyConversation } from '../ChatStage'
import type { TranscriptState, Turn } from '../model/types'
import { AgentNameContext, ChatActionsContext } from './context'
import { useFollowScroll } from './follow'
import { WorkingDots } from '../WorkingDots'
import { TurnView } from './TurnView'

/**
 * Changes whenever the newest turn grows anywhere: text streams in before
 * trailing artifacts and cards, so the last item alone is not enough.
 */
export function contentVersion(state: TranscriptState): string {
  const last = state.turns.at(-1)
  let text = 0
  let settled = 0
  for (const item of last?.items ?? []) {
    if (item.kind === 'text') text += item.text.length
    else if (item.kind === 'thinkingRef') text += item.text?.length ?? 0
    else if (item.kind === 'toolCall' && item.state !== 'running') settled++
  }
  return [
    state.turns.length,
    last?.status,
    last?.items.length,
    text,
    settled,
    state.pendingInputs.length,
  ].join(':')
}

/** The React key of each turn: the id it ran with, and never one that is taken. */
export function keysOf(
  turns: readonly Turn[],
  ...ids: readonly Readonly<Record<string, string>>[]
): string[] {
  const own = new Set(turns.map((turn) => turn.id))
  const used = new Set<string>()
  return turns.map((turn) => {
    const free = (key: string | undefined) => key && !used.has(key) && !own.has(key)
    const key = ids.map((by) => by[turn.id]).find(free) ?? turn.id
    used.add(key)
    return key
  })
}

/** A local note (a slash command's output), not a turn of the conversation. */
function isNoteTurn(turn: Turn): boolean {
  return !turn.userMessage && turn.items.every((item) => item.kind === 'note')
}

export interface TranscriptViewProps {
  state: TranscriptState
  loading: boolean
  error: string | null
  waitingApproval: boolean
  onRetryLoad(): void
  onLoadOlder(): Promise<void>
  /** Bumped by the composer on send: follow again. */
  followSignal: number
}

/** The scrolling transcript column with follow-to-latest and paging. */
export function TranscriptView(props: TranscriptViewProps) {
  const { state, loading, error, waitingApproval, followSignal } = props
  const follow = useFollowScroll(contentVersion(state))
  const scroller = useRef<HTMLDivElement | null>(null)
  const loadingOlder = useRef(false)
  const { resume, ref: followRef } = follow
  // Stable, so the scroller is attached once, not detached on every render.
  const attachScroller = useCallback(
    (el: HTMLDivElement | null) => {
      scroller.current = el
      followRef(el)
    },
    [followRef],
  )

  // A chat that opens: its conversation comes in as one, once it is there. Not one that
  // New session just made: its first message goes on from there.
  const created = useCreated()
  useEntrance('transcript', scroller, !loading && !created)

  useEffect(() => {
    if (followSignal > 0) resume()
  }, [followSignal, resume])

  const { onLoadOlder } = props
  const { preserveOnPrepend } = follow
  const maybeLoadOlder = useCallback(() => {
    const el = scroller.current
    if (!el || loadingOlder.current || !state.hasMore || el.scrollTop > 40) return
    loadingOlder.current = true
    const restore = preserveOnPrepend()
    void onLoadOlder()
      .then(() => requestAnimationFrame(restore))
      .finally(() => {
        loadingOlder.current = false
      })
  }, [state.hasMore, onLoadOlder, preserveOnPrepend])

  // A window too short to scroll (a page cut by its byte budget) never gets
  // a scroll event: load on, until it fills the view or history runs out.
  const rows = state.rows.length
  useEffect(() => {
    if (loading || !state.hasMore) return
    const el = scroller.current
    if (el && el.scrollHeight <= el.clientHeight + 40) maybeLoadOlder()
  }, [loading, state.hasMore, rows, maybeLoadOlder])

  // The newest turn finishing on screen (live → done): its work folds away
  // instead of snapping shut, and what the reader had open in it stays open.
  // A turn loaded from history is never marked.
  const lastTurn = state.turns.at(-1)
  const lastLive = lastTurn?.status === 'live'
  const [wasLive, setWasLive] = useState(lastLive)
  const [liveKey, setLiveKey] = useState<string | null>(null)
  const [settleKey, setSettleKey] = useState<string | null>(null)
  if (lastLive && liveKey !== lastTurn.id) setLiveKey(lastTurn.id)
  if (wasLive !== lastLive) {
    setWasLive(lastLive)
    setSettleKey(!lastLive && lastTurn?.status === 'done' ? liveKey : null)
  }
  const settlingIndex =
    settleKey && lastTurn?.status === 'done' && !isNoteTurn(lastTurn) ? state.turns.length - 1 : -1

  // What is there when the conversation is does not arrive, also a turn that runs: only
  // what comes while one looks.
  const [there, setThere] = useState<string | null>()
  if (!loading && there === undefined) setThere(lastTurn?.id ?? null)

  // History brings a finished turn back under another id, perhaps only after the next
  // one has started. It keeps the key it ran with for good: drawn anew, what one opened
  // in it would be closed, and it would be laid out at a guessed height while one reads.
  // The reducer knows which turn it was by its message (`ranAs`); one that was started
  // elsewhere has no message here, and is known only by being the last.
  const [lastAs, setLastAs] = useState<Record<string, string>>({})
  const settledId = state.turns[settlingIndex]?.id
  if (settledId && settleKey && lastAs[settledId] !== settleKey)
    setLastAs({ ...lastAs, [settledId]: settleKey })
  const keys = keysOf(state.turns, state.ranAs, lastAs)

  const lastUserIndex = state.turns.reduce((acc, turn, i) => (turn.userMessage ? i : acc), -1)

  const empty = !error && !loading && state.turns.length === 0
  const agentName = useAgentName()

  // The bottom edge fades into the canvas, so the composer reads as floating.
  return (
    <AgentNameContext.Provider value={agentName}>
      <ReaderContext value={follow.folds}>
        <div className="chat-fade relative min-h-0 flex-1">
          <div
            ref={attachScroller}
            onScroll={maybeLoadOlder}
            // The log scrolls on its own: keyboard users scroll it once it has focus.
            tabIndex={0}
            role="log"
            aria-label={t('webChat.transcriptLabel')}
            aria-busy={loading || undefined}
            className="chat-scroller scroll-contained h-full focus-visible:-outline-offset-2"
          >
            <div className="chat-column chat-turns flex min-h-full flex-col">
              {state.hasMore ? (
                <p
                  className="flex items-center justify-center gap-2.5 text-small text-text-muted"
                  role="status"
                >
                  <WorkingDots />
                  {t('webChat.loadOlder')}
                </p>
              ) : null}
              {error && state.turns.length === 0 ? (
                <ErrorState
                  title={t('webChat.historyFailed')}
                  message={error}
                  onRetry={props.onRetryLoad}
                />
              ) : empty ? (
                <EmptyConversation />
              ) : (
                state.turns.map((turn, i) => (
                  <TurnView
                    key={keys[i]}
                    turn={turn}
                    answered={i < lastUserIndex}
                    waitingApproval={waitingApproval}
                    last={i === state.turns.length - 1}
                    settled={i === settlingIndex}
                    there={turn.id === there}
                  />
                ))
              )}
              {state.pendingInputs.length ? (
                <section
                  aria-label={t('webChat.gatewayQueued')}
                  className="flex flex-col items-end gap-1.5"
                >
                  {state.pendingInputs.map((input, i) => (
                    <p
                      key={input.task_id ?? i}
                      className="chat-enter chat-user-bubble chat-pending text-text-muted"
                    >
                      {input.steer
                        ? t('webChat.gatewayQueuedSteer', { text: input.text ?? '' })
                        : t('webChat.gatewayQueuedNext', { text: input.text ?? '' })}
                    </p>
                  ))}
                </section>
              ) : null}
            </div>
          </div>
          {/* Always mounted, so it can leave as smoothly as it arrives; hidden
          (and out of the tab order) while following. */}
          <div
            className="chat-latest pointer-events-none absolute inset-x-0 bottom-3 z-[1] flex justify-center"
            data-show={follow.showLatest}
            inert={!follow.showLatest}
            aria-hidden={!follow.showLatest || undefined}
          >
            <Button
              variant="secondary"
              size="sm"
              onClick={follow.resume}
              className="chat-latest-button pointer-events-auto"
            >
              <ArrowDown />
              {t('webChat.latest')}
            </Button>
          </div>
        </div>
      </ReaderContext>
    </AgentNameContext.Provider>
  )
}

/** The answering agent's display name, from the session key and the agent list. */
function useAgentName(): string {
  const sessionKey = useContext(ChatActionsContext)?.sessionKey ?? ''
  const agents = useAgents()
  const id = agentOfSessionKey(sessionKey) ?? ''
  const name = agents.data?.find((a) => a.id === id)?.name
  // Until the list answers (or without one), the id, capitalised.
  return name ?? id.charAt(0).toUpperCase() + id.slice(1)
}
