import { create } from 'zustand'
import type { WsRpcClient } from '@/lib/ws-rpc'
import { useApprovals } from '@/services/approval-monitor'
import { canonicalSessionKey } from '@/views/chat/logic'
import {
  clickBeat,
  derivePetState,
  idleFidget,
  nextTurnActivity,
  petBubble,
  summarizeActivity,
  type PetBubble,
  type PetState,
  type TurnActivity,
  type TurnEvent,
} from '@shared/pet'
import { useGateway } from './gateway'
import { useLive } from './live'

/** How long a one-shot beat (wave, jump, failed) holds before activity resumes. */
export const PET_BEAT_MS = 3200
/** How long a news bubble (a trade settled, a job ran) stays up. */
export const PET_NEWS_MS = 4000

type Beat = 'wave' | 'jump' | 'failed'

interface PetStore {
  /** A transient beat that outranks the steady signals until it expires. */
  beat: { state: Beat; until: number } | null
  /** Live, derived on every change of the signals below. */
  state: PetState
  /** What the pet is saying, if anything. */
  bubble: PetBubble | null
  /** A click on the pet: a wave, or a jump for a quick burst of clicks. */
  poke(): void
  recompute(): void
}

let beatTimer: ReturnType<typeof setTimeout> | null = null
let newsTimer: ReturnType<typeof setTimeout> | null = null
let idleTimer: ReturnType<typeof setTimeout> | null = null
let clicks: number[] = []
let news: PetBubble | null = null
/** Per streaming session: tools running, model thinking. */
const activity = new Map<string, TurnActivity>()

/**
 * The pet's activity state, Hermes' priority order over the signals the
 * app already tracks: a failed/finished task event (beat), approvals
 * waiting, a turn streaming (useLive) and what that turn is doing (a tool
 * running, the model thinking), the gateway down (failed).
 */
export const usePet = create<PetStore>((set, get) => {
  const compute = (): { state: PetState; bubble: PetBubble | null } => {
    const now = Date.now()
    const beat = get().beat && get().beat!.until > now ? get().beat : null
    const live = useLive.getState().ids
    const busy = live.size > 0
    const approvals = useApprovals.getState().pending.length
    const gatewayDown = useGateway.getState().status.state === 'error'
    // Only turns still streaming count: a session that stopped mid-tool
    // must not leave her running forever.
    for (const key of activity.keys()) if (!live.has(key)) activity.delete(key)
    const { toolRunning, reasoning } = summarizeActivity(activity.values())
    const state = derivePetState({
      error: beat?.state === 'failed' || gatewayDown,
      celebrate: beat?.state === 'jump',
      justCompleted: beat?.state === 'wave',
      awaitingInput: approvals > 0,
      toolRunning: busy && toolRunning,
      reasoning: busy && reasoning,
      busy,
    })
    return { state, bubble: petBubble({ news, gatewayDown, approvals }) }
  }
  return {
    beat: null,
    state: 'idle',
    bubble: null,
    poke() {
      const next = clickBeat(clicks, Date.now())
      clicks = next.history
      setBeat(next.beat)
    },
    recompute() {
      const next = compute()
      const cur = get()
      if (next.state !== cur.state || !sameBubble(next.bubble, cur.bubble)) set(next)
      scheduleIdle(next.state)
    },
  }
})

function sameBubble(a: PetBubble | null, b: PetBubble | null): boolean {
  if (a === b) return true
  if (!a || !b || a.key !== b.key) return false
  return JSON.stringify(a.vars ?? {}) === JSON.stringify(b.vars ?? {})
}

function setBeat(state: Beat): void {
  usePet.setState({ beat: { state, until: Date.now() + PET_BEAT_MS } })
  usePet.getState().recompute()
  if (beatTimer) clearTimeout(beatTimer)
  beatTimer = setTimeout(() => {
    usePet.setState({ beat: null })
    usePet.getState().recompute()
  }, PET_BEAT_MS)
}

/** Say something for a moment. */
function say(bubble: PetBubble): void {
  news = bubble
  usePet.getState().recompute()
  if (newsTimer) clearTimeout(newsTimer)
  newsTimer = setTimeout(() => {
    news = null
    usePet.getState().recompute()
  }, PET_NEWS_MS)
}

/**
 * A pet left idle fidgets now and then (a wave, a little jump), so a quiet
 * window still has her alive in it. Any other state cancels the wait; going
 * idle again starts a fresh one.
 */
function scheduleIdle(state: PetState): void {
  if (state !== 'idle') {
    if (idleTimer) clearTimeout(idleTimer)
    idleTimer = null
    return
  }
  if (idleTimer) return
  const next = idleFidget()
  idleTimer = setTimeout(() => {
    idleTimer = null
    if (usePet.getState().state === 'idle') setBeat(next.beat)
  }, next.delayMs)
}

function sessionKeyOf(payload: unknown): string {
  const p = (payload ?? {}) as { session_key?: unknown; sessionKey?: unknown }
  const key = p.session_key ?? p.sessionKey
  // The same form ChatView marks live under, or the turn is dropped as gone.
  return typeof key === 'string' ? canonicalSessionKey(key) : ''
}

/**
 * Subscribe once from the app root. Task terminals and what a turn is doing
 * come from the gateway event stream; the steady signals are other stores.
 */
export function bindPetSignals(rpc: WsRpcClient): () => void {
  const recompute = () => usePet.getState().recompute()
  const track = (event: TurnEvent) => (payload: unknown) => {
    const key = sessionKeyOf(payload)
    activity.set(key, nextTurnActivity(activity.get(key), event))
    recompute()
  }
  const offs = [
    useLive.subscribe(recompute),
    useApprovals.subscribe(recompute),
    useGateway.subscribe(recompute),
    rpc.on('task.succeeded', () => setBeat('wave')),
    rpc.on('task.failed', () => setBeat('failed')),
    rpc.on('task.timeout', () => setBeat('failed')),
    rpc.on('session.event.thinking', track('thinking')),
    rpc.on('session.event.tool_use_start', track('tool_use_start')),
    rpc.on('session.event.tool_result', track('tool_result')),
    rpc.on('session.event.text_delta', track('text_delta')),
    rpc.on('session.event.state_change', (payload: unknown) => {
      const p = (payload ?? {}) as { to_state?: unknown; toState?: unknown }
      if ((p.to_state ?? p.toState) === 'thinking') track('thinking')(payload)
    }),
    // Bigger news than a finished turn: she jumps, and says what happened.
    rpc.on('trading.order.finished', (payload: unknown) => {
      const status = (payload as { order?: { status?: string } } | undefined)?.order?.status
      if (status === 'confirmed') {
        setBeat('jump')
        say({ key: 'pet.bubble.trade' })
      } else if (status === 'failed') {
        setBeat('failed')
        say({ key: 'pet.bubble.tradeFailed' })
      }
    }),
    rpc.on('cron.run.finished', (payload: unknown) => {
      const p = (payload ?? {}) as { success?: boolean }
      if (p.success === false) {
        setBeat('failed')
        say({ key: 'pet.bubble.jobFailed' })
      } else {
        setBeat('jump')
        say({ key: 'pet.bubble.job' })
      }
    }),
    rpc.on('flows.run', (payload: unknown) => {
      const status = (payload as { status?: string } | undefined)?.status
      if (status === 'done') {
        setBeat('jump')
        say({ key: 'pet.bubble.flow' })
      } else if (status === 'failed') {
        setBeat('failed')
        say({ key: 'pet.bubble.flowFailed' })
      }
    }),
  ]
  recompute()
  return () => {
    offs.forEach((off) => off())
    for (const timer of [idleTimer, newsTimer]) if (timer) clearTimeout(timer)
    idleTimer = null
    newsTimer = null
    news = null
    activity.clear()
  }
}
