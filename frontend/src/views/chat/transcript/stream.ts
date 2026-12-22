// Chat transcript — imperative streaming renderer.
// This module is the reviewed imperative boundary of the chat-view
// migration (design §2.1): the transcript/streaming region is ported as
// near-verbatim imperative DOM code (innerHTML/appendChild/manual scroll)
// inside a ref container, NOT reactified. The legacy source is
// static/js/views/chat.js; each method below carries the cited legacy line
// range it was ported from. Module-level `let _foo` globals in the legacy IIFE
// become fields on the controller instance; functions that live OUTSIDE the
// ported ranges (Markdown, the strip helpers, _addMessage, router-fx, run-state
// sync, diagnostics, …) are injected as `deps`; the React integration supplies
// their production implementations while safe defaults keep focused tests
// standalone.
// The one pure, timing-independent piece — the 800-event seq de-dup window —
// is extracted as `createSeqGate` and unit-tested (stream.test.ts). The DOM
// mutation is verified by a live-browser sweep (parity matrix), not RTL.

import { t } from '@/i18n'
import '@/i18n/en/chat'

import type { StreamEventPayload } from '../types'
import { createToolRenderer, type ToolRenderer, type ToolRendererDeps } from './tools'
import {
  createArtifactRenderer,
  type Artifact,
  type ArtifactRenderer,
  type ArtifactRendererDeps,
} from './artifacts'
import {
  createRouterFxRenderer,
  createRouterFxRegistry,
  routerFxLoadPref,
  routerFxSavePref,
  type RouterFxRenderer,
  type RouterFxRegistry,
  type RouterFxPref,
} from './routerFx'
import {
  createCompactionRenderer,
  type CompactionRenderer,
  type CompactionSummary,
} from './compaction'
import { createThinkingBlock } from './thinking'

/* ── Constants (ported verbatim from chat.js) ───────────────────────────── */

// server should emit a terminal event first; this is the backstop.
export const DEFAULT_STREAM_IDLE_TIMEOUT_MS = 210000
// bounded de-dup memory of recently-seen stream_seq values.
export const STREAM_SEQ_SEEN_WINDOW = 800
// thinking indicator show delay + auto-hide TTL.
export const THINKING_DELAY_MS = 400
export const THINKING_TTL_MS = 60000
// "Watching · N.Ns" verb cycle for the thinking indicator.
export function capVerbs(): readonly string[] {
  return [
    t('chat.verbWatching'),
    t('chat.verbTracking'),
    t('chat.verbSensing'),
    t('chat.verbPulsing'),
    t('chat.verbThinking'),
    t('chat.verbDrafting'),
    t('chat.verbPolishing'),
  ]
}
export const CAP_DWELL_MS = 2500
// hint/reveal classes toggled on the streaming bubble.
export const AWAITING_MODEL_CLASS = 'awaiting-model'
export const STREAM_ACTIVE_MARK_CLASS = 'streaming-active-mark'
export const STREAM_ACTIVE_MARK_DELAY_MS = 3500
// remain pinned while the viewport is within 60px of the end.
export const AUTO_SCROLL_BOTTOM_GAP_PX = 60

/**
 * How far above the tail the reader must be before the "jump to latest"
 * affordance appears. Deliberately larger than `AUTO_SCROLL_BOTTOM_GAP_PX` so
 * there is a dead band between "following paused" and "offer a way back" — a
 * reader nudging a few lines up does not get a button flickering at them.
 */
export const JUMP_TO_TAIL_GAP_PX = 160

/* ── Pure seq gate (ported verbatim ) ─────────────── */

/**
 * The per-session stream_seq de-duplication window. Ported verbatim from
 * legacy chat.js `_sessionStreamSeq` / `_setSessionStreamSeq` /
 * `_sessionStreamSeqSeen` / `_markSessionStreamSeqSeen`,
 * which `_acceptStreamSeq` drives. Kept pure (no DOM, no
 * timers) so it is unit-testable in isolation — the sanctioned test surface for
 * this task.
 */
export function createSeqGate() {
  // one high-water number and one seen-Set per session key.
  const streamSeqBySession = new Map<string, number>()
  const streamSeqSeenBySession = new Map<string, Set<number>>()

  function sessionStreamSeq(key: string): number {
    const stored = streamSeqBySession.get(key || '')
    return typeof stored === 'number' && Number.isFinite(stored) ? stored : 0
  }

  // (the `_lastStreamSeq` mirror there is a live-view concern
  // handled by the controller, not the pure gate).
  function setSessionStreamSeq(key: string, seq: number): void {
    if (!key || typeof seq !== 'number' || !Number.isFinite(seq)) return
    const next = Math.max(sessionStreamSeq(key), seq)
    streamSeqBySession.set(key, next)
  }

  function sessionStreamSeqSeen(key: string): Set<number> {
    const canonicalKey = key || ''
    let seen = streamSeqSeenBySession.get(canonicalKey)
    if (!seen) {
      seen = new Set<number>()
      streamSeqSeenBySession.set(canonicalKey, seen)
    }
    return seen
  }

  // the accept/de-dup decision + bounded pruning.
  function accept(key: string, seq: number): boolean {
    if (!key || typeof seq !== 'number' || !Number.isFinite(seq)) return true
    const seen = sessionStreamSeqSeen(key)
    if (seen.has(seq)) return false
    seen.add(seq)
    setSessionStreamSeq(key, seq)

    const highWater = sessionStreamSeq(key)
    const pruneBefore = highWater - STREAM_SEQ_SEEN_WINDOW
    if (seen.size > STREAM_SEQ_SEEN_WINDOW) {
      seen.forEach((value) => {
        if (value < pruneBefore) seen.delete(value)
      })
    }
    return true
  }

  /**
   * Forget everything seen for a session. For a gateway whose stream for it
   * started over (a restart, a buffer it no longer holds): its next frames
   * reuse low `stream_seq` values that are new, not duplicates.
   */
  function reset(key: string): void {
    const canonicalKey = key || ''
    streamSeqBySession.delete(canonicalKey)
    streamSeqSeenBySession.delete(canonicalKey)
  }

  return {
    accept,
    /** Seed/synchronize a server-advertised high-water value without marking a replay duplicate. */
    sync: setSessionStreamSeq,
    /** High-water accepted seq for a session (parity `_sessionStreamSeq`). */
    highWater: sessionStreamSeq,
    reset,
  }
}

export type SeqGate = ReturnType<typeof createSeqGate>

/* ── Injected dependencies ──────────────────────────────────────────────── */

/** A parked text/tool segment inside the streaming bubble. */
interface StreamSegment {
  type: 'text' | string
  raw: string
  el: HTMLElement | null
}

/**
 * Parked live-stream state for a backgrounded session
 *. Only the fields this task's methods read/write are
 * modelled; router-fx and the send path supply the external anchor operations.
 */
interface ParkedStreamState {
  isStreaming: boolean
  streamBubble: HTMLElement | null
  streamSessionKey: string
  streamRaw: string
  liveUserAnchor: HTMLElement | null
  segments: StreamSegment[]
  activeTextSeg: HTMLElement | null
  activeTextRaw: string
  streamArtifacts: Artifact[]
  lastVisibleStreamEvent: string
  routerStrips: HTMLElement[]
  streamGeneration: number
  autoScroll: boolean
  pendingFinalizedAssistantBubble: HTMLElement | null
  pendingFinalizedAssistantFallbackId: string
}

/**
 * The markdown renderer the flush path uses (legacy `Markdown`, markdown.js).
 * Injected so the integration can supply the shared renderer; the default is a
 * text-only escape so the bubble still shows content standalone.
 */
export interface MarkdownDep {
  render(text: string): string
  bindCopy(el: HTMLElement): void
  bindHighlight?(el: HTMLElement): void
  /**
   * Highlighting while a reply streams in; `source` is the Markdown just
   * rendered into `el`. Runs on every flush, so it should only touch what has
   * stopped changing. Without it the flush falls back to bindHighlight.
   */
  bindStreamingHighlight?(el: HTMLElement, source: string): void
  /** Drop what bindStreamingHighlight kept for the stream that just started or ended. */
  resetStreamingHighlight?(): void
}

/**
 * Shared transcript header cursor. Legacy owns one `_lastHeaderDay` /
 * `_lastHeaderRole` pair across history rows, live messages and streaming
 * bubbles; keeping the ref shared prevents live/reload grouping drift.
 */
export interface TranscriptHeaderStateRef {
  current: {
    day: string
    role: string
  }
}

/**
 * Everything the ported streaming region references that lives OUTSIDE the
 * cited ranges. All optional: each has a faithful-enough default so the
 * controller is usable in focused tests. The production wiring (router-fx,
 * run-state, history sync, messages, toasts and diagnostics) is supplied by
 * `useTranscript`.
 */
export interface StreamControllerDeps {
  markdown?: MarkdownDep
  /**
   * chart.ts `mountCharts` — draw chart-artifact placeholders that just entered
   * `container`. AgentOS-native (no legacy counterpart). Default: no-op.
   */
  mountCharts?: (container: HTMLElement) => void
  /** /391 — display-text sanitizers. Default: identity. */
  stripProtocolTextLeak?: (text: string) => string
  stripDirectiveTags?: (text: string) => string
  stripGeneratedArtifactMarkers?: (text: string) => string
  /** — HTML-escape a string. Default: minimal entity escape. */
  esc?: (s: string) => string
  /** — role → display label. Default: capitalized role. */
  displayRoleLabel?: (role: string) => string
  /** — day separator key + human label. */
  dayKey?: (iso: string) => string
  dayLabel?: (dayKey: string) => string
  /** Shared legacy `_lastHeaderDay` / `_lastHeaderRole` cursor. */
  headerState?: TranscriptHeaderStateRef
  /** — append a plain (non-streaming) message row. */
  addMessage?: (role: string, text: string, timestamp?: string) => HTMLElement | null
  /** — stamp history identity onto a finalized bubble. */
  stampHistoryElement?: (
    el: HTMLElement,
    stableIdentity: string,
    role: string,
    text: string,
    transcriptId?: string | null,
    ts?: string | number | null,
  ) => void
  /** — attach the hover Copy/Regenerate toolbar. */
  attachHoverActions?: (el: HTMLElement, role: string) => void
  /**
   * observe the just-finalized assistant bubble after the
   * controller has recorded its own reconciliation state.
   */
  markPendingFinalizedAssistantBubble?: (el: HTMLElement, cleanedText: string) => void
  /** Observe the controller clearing its pending-finalized reconciliation state. */
  clearPendingFinalizedAssistantBubble?: () => void
  /** /6951 — session run-status sync (running / approval). */
  applySessionRunState?: (state: Record<string, unknown>) => void
  /** — refresh the Send/Stop button affordance. */
  updateSendButton?: () => void
  /** — record a finished assistant message for export. */
  pushMessage?: (message: Record<string, unknown>) => void
  /* ── router-fx (Task 6 — routerFx.ts, composed below) ─────────────────────
   * The controller composes `createRouterFxRenderer` and wires the stream
   * lifecycle's router-fx hooks (settle-for-output, cancel-scan, staticize,
   * pause/resume, live-strip/anchor lookups, dock predicate) to it. The
   * renderer's inputs are injected here so the chat config loader can feed the
   * SAME tier registry + visualisation pref the config-load path populates.
   * Sensible faithful defaults let the controller stand alone:
   * `routerFxRegistry` — a fresh empty registry (config unknown → strips
   * stay suppressed until config lands, matching legacy `configTiers===null`).
   * `routerFxPref` — enabled by default, hydrated from localStorage
   * (`agentos-router-fx`) via `routerFxLoadPref`.
   * `routerFeatureEnabled` — false until the operator routing flag is known.
   * `routerFxDock` — legacy `_routerFxDock`: a DOM ELEMENT, not a flag.
   * Default null (no mounted dock) → all strips suppressed,
   * exactly as legacy `if (!_routerFxDock)` short-circuits. */
  routerFxRegistry?: RouterFxRegistry
  routerFxPref?: RouterFxPref
  routerFeatureEnabled?: () => boolean
  /**
   * True while the user has pinned a router tier. Default: false (unpinned).
   * A pin decides the route before the router runs, so the strip would animate
   * a deliberation that never happened.
   */
  routePinned?: () => boolean
  routerFxDock?: () => HTMLElement | null
  /** — await the router-fx config-ready gate. Default: resolve now. */
  routerFxAwaitConfig?: () => Promise<void>
  /** chat.js `_historyHasRendered` — has the history render completed. Default: true. */
  historyHasRendered?: () => boolean
  /** chat.js `_historyHydrating` — is the history render in progress. Default: false. */
  historyHydrating?: () => boolean
  // Stream-lifecycle router-fx hook overrides. Default to the composed
  // `routerFxRenderer` methods; kept overridable so a test/integration can
  // stub them without re-composing the renderer.
  routerFxSettleForOutput?: () => void
  cancelPendingRouterFxScan?: (reason: string) => void
  routerFxStaticizeCompletedStrips?: (key: string) => void
  currentSessionLiveRouterStrips?: (key: string) => HTMLElement[]
  currentSessionLiveUserAnchor?: (key: string) => HTMLElement | null
  routerFxPauseScanTimers?: (el: HTMLElement) => void
  routerFxResumeLiveStrip?: (el: HTMLElement) => void
  insertLiveRouterStripForAnchor?: (
    el: HTMLElement,
    anchor: HTMLElement | null,
    bubble: HTMLElement | null,
  ) => void
  /* ── compaction (Task 7 — compaction.ts, composed below) ──────────────────
   * The controller composes `createCompactionRenderer` and OWNS the
   * compaction-in-flight state — so `isCompactInFlight-
   * ForCurrentSession` is now sourced from the compaction renderer, not this
   * dep — and wires the compaction toast to router-fx suppression. The renderer
   * reads the history summary array + pending-queue helpers that live outside
   * the streaming range; those are injected here. */
  /** chat.js `_historyCompactionSummaries` — history summary rows, read live.
   * Default: none (the history renderer feeds the real array). */
  getHistoryCompactionSummaries?: () => CompactionSummary[]
  /** `_scheduleHistorySync` — debounced history refresh. */
  scheduleHistorySync?: () => void
  /** `_schedulePendingDrainAfterTerminal`. Default: no-op. */
  schedulePendingDrainAfterTerminal?: () => void
  /** `_popAllPendingIntoComposer`. Default: false. */
  popAllPendingIntoComposer?: () => boolean
  /** chat.js `_pendingQueue.length`. Default: 0. */
  pendingQueueLength?: () => number
  /** — true while any router strip is still scanning. */
  routerScanActive?: () => boolean
  /** — the debounced history-sync timer handle to cancel. */
  clearHistorySyncTimer?: () => void
  /** chat.js:* — the shared per-session parked-state map. */
  liveStreamStateBySession?: Map<string, ParkedStreamState>
  /** The active session key (legacy `_sessionKey`), read live. */
  getSessionKey?: () => string
  /**
   * chat.js `App.getAuthToken` — the connection auth token, appended to
   * artifact preview/download URLs . Default: "".
   */
  getAuthToken?: () => string
  /**
   * Ticketed file URLs for artifact previews and downloads (artifacts.ts
   * `resolveTicket`, lib/artifact-tickets.ts). Default: absent (legacy URLs).
   */
  resolveTicket?: ArtifactRendererDeps['resolveTicket']
  /**
   * chat.js `UI.toast` — a transient toast surface (used by the artifact
   * download-failure path, ). Production injects Sonner; the default
   * remains a no-op for standalone controller tests.
   */
  toast?: (message: string, kind?: string, durationMs?: number) => void
  /**
   * the abort flag (`_aborted`, set in `_onSend`/ESC). When true,
   * `appendDelta` drops incoming deltas. Production injects the send/abort flag;
   * default `false` avoids spuriously suppressing standalone streams.
   */
  isAborted?: () => boolean
  /** chat.js:* — the diagnostics ring (legacy `_chatDiag`). Default: no-op. */
  diag?: (event: string, detail: Record<string, unknown>) => void
  /**
   * `UI.modal` — open the "View full" tool-result modal. Production
   * injects the React modal bridge; default no-op keeps tool cards standalone.
   */
  openModal?: (title: string, html: string, buttons: Array<Record<string, unknown>>) => void
  /** ask_user card → send the composed answer via the composer's chat.send path. */
  sendUserAnswer?: (text: string) => boolean
  /** sessions_spawn(runtime="acp") → the harness run card (transcript/acp.ts). */
  harnessCard?: ToolRendererDeps['harnessCard']
  /** "Open in Files" / "Open in Browser" on finished tool rows (tools.ts). Read live. */
  toolRowActions?: ToolRendererDeps['toolRowActions']
  /** A live result of a file-changing tool arrived (tools.ts). */
  workspaceWrite?: ToolRendererDeps['workspaceWrite']
  /**
   * `_addMessage` with provenance options — append the subagent
   * completion system row. Distinct from `addMessage` above (which is the
   * streaming timeout/error 3-arg form); this is the 4-arg provenance form the
   * subagent path needs. Production injects the real message builder.
   */
  addMessageWithOptions?: (
    role: string,
    text: string,
    timestamp: number,
    options: Record<string, unknown>,
  ) => HTMLElement | null
}

/* ── Default dep implementations ────────────────────────────────────────── */

const defaultEsc = (s: string): string =>
  String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')

const defaultMarkdown: MarkdownDep = {
  // Text-only fallback for standalone controller consumers. The chat view
  // injects its sanitized marked/DOMPurify renderer through this seam.
  render: (text: string): string => defaultEsc(text).replace(/\n/g, '<br>'),
  bindCopy: (): void => {},
  bindHighlight: (): void => {},
}

/* ── Controller ─────────────────────────────────────────────────────────── */

/**
 * Create the imperative streaming controller bound to a scroll-container ref.
 * The methods are the legacy streaming functions with module-globals rebound to
 * fields on the returned closure state. `containerRef.current` is legacy
 * `_thread`.
 */
export function createStreamController(
  containerRef: React.RefObject<HTMLElement | null>,
  deps: StreamControllerDeps = {},
) {
  /* ── injected deps with defaults ──────────────────────────────────────── */
  const Markdown = deps.markdown ?? defaultMarkdown
  const stripProtocolTextLeak = deps.stripProtocolTextLeak ?? ((t: string) => t)
  const stripDirectiveTags = deps.stripDirectiveTags ?? ((t: string) => t)
  const stripGeneratedArtifactMarkers = deps.stripGeneratedArtifactMarkers ?? ((t: string) => t)
  const esc = deps.esc ?? defaultEsc
  const displayRoleLabel =
    deps.displayRoleLabel ??
    ((role: string) => (role ? role.charAt(0).toUpperCase() + role.slice(1) : ''))
  const dayKey = deps.dayKey ?? (() => '')
  const dayLabel = deps.dayLabel ?? ((k: string) => k)
  const headerState = deps.headerState ?? { current: { day: '', role: '' } }
  const addMessage = deps.addMessage ?? (() => null)
  const stampHistoryElement = deps.stampHistoryElement ?? (() => {})
  const attachHoverActions = deps.attachHoverActions ?? (() => {})
  const applySessionRunState = deps.applySessionRunState ?? (() => {})
  const updateSendButton = deps.updateSendButton ?? (() => {})
  const pushMessage = deps.pushMessage ?? (() => {})
  // Compaction-in-flight ownership moved to the composed compaction renderer
  // (Task 7, created below). Router-fx + the thinking indicator gate on it, but
  // only ever CALL it (never at composition time), so a late-bound delegate is
  // safe: it resolves to `compactionRenderer.isCompactInFlightForCurrentSession`
  // once that is assigned, and is a no-op (false) before then.
  let compactionRenderer: CompactionRenderer | null = null
  const isCompactInFlightForCurrentSession = (): boolean =>
    compactionRenderer ? compactionRenderer.isCompactInFlightForCurrentSession() : false
  const clearHistorySyncTimer = deps.clearHistorySyncTimer ?? (() => {})
  const scheduleHistorySync = deps.scheduleHistorySync ?? (() => {})
  const liveStreamStateBySession =
    deps.liveStreamStateBySession ?? new Map<string, ParkedStreamState>()
  const getSessionKey = deps.getSessionKey ?? (() => '')
  const getAuthToken = deps.getAuthToken ?? (() => '')
  const toast = deps.toast ?? (() => {})
  const isAborted = deps.isAborted ?? (() => false)
  const diag = deps.diag ?? (() => {})
  const openModal = deps.openModal ?? (() => {})
  const addMessageWithOptions = deps.addMessageWithOptions ?? (() => null)

  const thread = (): HTMLElement | null => containerRef.current

  /* ── router-fx renderer (Task 6 — routerFx.ts) ────────────────────────────
   * Composed exactly how the tool/artifact renderers are: the controller owns
   * the tier registry + visualisation pref (so the config loader can feed the
   * same instances later) and wires the stream lifecycle's router-fx hooks to
   * the renderer's methods. `scrollToBottom` below is a hoisted `function`, safe
   * to reference from here. */
  const routerFxRegistry = deps.routerFxRegistry ?? createRouterFxRegistry()
  const routerFxPref = deps.routerFxPref ?? { enabled: true, variant: 'default' }
  if (!deps.routerFxPref) routerFxLoadPref(routerFxPref)
  const routerFxRenderer: RouterFxRenderer = createRouterFxRenderer({
    thread,
    dock: deps.routerFxDock ?? (() => null),
    getSessionKey: () => getSessionKey() || '',
    registry: routerFxRegistry,
    pref: routerFxPref,
    routerFeatureEnabled: deps.routerFeatureEnabled ?? (() => false),
    isRoutePinned: deps.routePinned ?? (() => false),
    esc,
    scrollToBottom: () => scrollToBottom(),
    isCompactInFlightForCurrentSession,
    historyHasRendered: deps.historyHasRendered ?? (() => true),
    historyHydrating: deps.historyHydrating ?? (() => false),
    awaitConfig: deps.routerFxAwaitConfig ?? (() => Promise.resolve()),
    diag,
  })

  // Stream-lifecycle router-fx hooks now route to the composed renderer
  //. Overridable, but the renderer is the default.
  const routerFxSettleForOutput =
    deps.routerFxSettleForOutput ?? (() => routerFxRenderer.settleForOutput())
  const cancelPendingRouterFxScan =
    deps.cancelPendingRouterFxScan ??
    ((reason: string) => routerFxRenderer.cancelPendingRouterFxScan(reason))
  const routerFxStaticizeCompletedStrips =
    deps.routerFxStaticizeCompletedStrips ??
    ((key: string) => routerFxRenderer.staticizeCompletedStrips(key))
  const currentSessionLiveRouterStrips =
    deps.currentSessionLiveRouterStrips ??
    ((key: string) => routerFxRenderer.currentSessionLiveRouterStrips(key))
  // The router-fx engine does not own the user row, so derive it from the live
  // transcript by default. Integrations may still override the lookup.
  const currentSessionLiveUserAnchor =
    deps.currentSessionLiveUserAnchor ?? ((key: string) => defaultCurrentSessionLiveUserAnchor(key))
  const routerFxPauseScanTimers =
    deps.routerFxPauseScanTimers ?? ((el: HTMLElement) => routerFxRenderer.pauseScanTimers(el))
  const routerFxResumeLiveStrip =
    deps.routerFxResumeLiveStrip ?? ((el: HTMLElement) => routerFxRenderer.resumeLiveStrip(el))
  const insertLiveRouterStripForAnchor =
    deps.insertLiveRouterStripForAnchor ??
    ((el: HTMLElement) => routerFxRenderer.insertLiveRouterStripForAnchor(el))
  // Legacy `if (_routerFxDock)` tests the dock ELEMENT's presence.
  const routerFxDock = () => routerFxRenderer.hasDock()
  const routerScanActive =
    deps.routerScanActive ??
    (() => routerFxRenderer.strips('.router-fx[data-scanning="true"]').length > 0)

  /* ── instance fields (legacy module-globals) ──────────────────────────── */
  const seqGate = createSeqGate()

  // idle timer, approval-pause flags
  let _streamIdleTimer: ReturnType<typeof setTimeout> | null = null
  let _streamIdlePausedForApproval = false
  let _approvalPendingForCurrentSession = false
  let _streamIdleTimeoutMs = DEFAULT_STREAM_IDLE_TIMEOUT_MS

  // chat.js stream lifecycle state
  let _isStreaming = false
  let _streamSessionKey = ''
  let _streamGeneration = 0
  let _streamRaw = ''
  let _segments: StreamSegment[] = []
  let _activeTextSeg: HTMLElement | null = null
  let _activeTextRaw = ''
  let _streamArtifacts: Artifact[] = []
  let _lastVisibleStreamEvent = ''
  let _streamBubble: HTMLElement | null = null
  let _autoScroll = true
  /** The last scrollTop seen or set, to tell the reader coming back down from one going up. */
  let _lastScrollTop = 0

  // the sticky web_search provider label for the running/settled
  // tool-card badge. Owned here so the tool renderer and the streaming path
  // share one value across a turn.
  let _searchProvider = ''

  // render debouncing
  let _renderDirty = false
  let _renderRafId: number | null = null

  // stream-active reveal window
  let _streamActiveMarkTimer: ReturnType<typeof setTimeout> | null = null
  let _streamActiveMarkVisibleStartedAt = 0

  // thinking indicator
  let _thinkingEl: HTMLElement | null = null
  let _thinkingDelayTimer: ReturnType<typeof setTimeout> | null = null
  let _thinkingTimerInterval: ReturnType<typeof setInterval> | null = null
  let _thinkingStartTime = 0

  // live thinking block — streamed model reasoning (session.event.thinking)
  let _thinkingBlockRow: HTMLElement | null = null
  let _thinkingBlockDetails: HTMLDetailsElement | null = null
  let _thinkingBlockContent: HTMLElement | null = null
  let _thinkingBlockRaw = ''

  // finalize/reconcile bookkeeping
  let _pendingFinalizedAssistantBubble: HTMLElement | null = null
  // Text the run streamed before its newest steered message. It is shown in
  // the bubble(s) above that message; the done frame's full text starts with
  // it, so the final reconcile leaves it out of the last bubble.
  let _textBeforeSteer = ''
  let _pendingFinalizedAssistantFallbackId = ''

  function isUserMessageElement(el: Element | null): el is HTMLElement {
    return (
      !!el && (el.classList.contains('user') || el.getAttribute('data-history-role') === 'user')
    )
  }

  function defaultCurrentSessionLiveUserAnchor(key: string): HTMLElement | null {
    const th = thread()
    if (!th || !key || !_isStreaming) return null
    const streamKey =
      _streamSessionKey || _streamBubble?.dataset.streamSessionKey || getSessionKey()
    if (streamKey && streamKey !== key) return null

    let candidate = _streamBubble?.previousElementSibling || null
    while (candidate) {
      if (isUserMessageElement(candidate)) return candidate
      candidate = candidate.previousElementSibling
    }
    const users = th.querySelectorAll<HTMLElement>('.msg.user, .msg[data-history-role="user"]')
    return users.length > 0 ? users[users.length - 1]! : null
  }

  function markPendingFinalizedAssistantBubble(bubble: HTMLElement, cleanedText: string): void {
    if (!bubble || !cleanedText) return
    _pendingFinalizedAssistantBubble = bubble
    _pendingFinalizedAssistantFallbackId = `assistant|${cleanedText.trim()}`
    bubble.dataset.pendingFinalizedAssistant = 'true'
    bubble.dataset.pendingFinalizedSessionKey = getSessionKey() || ''
    bubble.dataset.pendingFinalizedFallbackId = _pendingFinalizedAssistantFallbackId
    deps.markPendingFinalizedAssistantBubble?.(bubble, cleanedText)
  }

  function clearPendingFinalizedAssistantBubble(): void {
    if (_pendingFinalizedAssistantBubble) {
      delete _pendingFinalizedAssistantBubble.dataset.pendingFinalizedAssistant
      delete _pendingFinalizedAssistantBubble.dataset.pendingFinalizedSessionKey
      delete _pendingFinalizedAssistantBubble.dataset.pendingFinalizedFallbackId
    }
    _pendingFinalizedAssistantBubble = null
    _pendingFinalizedAssistantFallbackId = ''
    deps.clearPendingFinalizedAssistantBubble?.()
  }

  function isPendingFinalizedAssistantBubble(el: HTMLElement | null): boolean {
    return !!(
      el &&
      el === _pendingFinalizedAssistantBubble &&
      el.dataset.pendingFinalizedAssistant === 'true' &&
      el.dataset.pendingFinalizedSessionKey === (getSessionKey() || '')
    )
  }

  /* ── seq accept ───────────────────────────────────── */

  function sessionKeyFromPayload(payload: StreamEventPayload | undefined): string {
    const p = payload as { key?: string; session_key?: string; sessionKey?: string } | undefined
    return p?.key || p?.session_key || p?.sessionKey || ''
  }

  function acceptStreamSeq(payload: StreamEventPayload): boolean {
    const seq = (payload as { stream_seq?: unknown })?.stream_seq
    if (typeof seq !== 'number' || !Number.isFinite(seq)) return true
    const key = sessionKeyFromPayload(payload) || getSessionKey() || ''
    return seqGate.accept(key, seq)
  }

  function resetStreamSeq(key: string): void {
    seqGate.reset(key || getSessionKey() || '')
  }

  function syncLastStreamSeqFromSession(key: string, currentSeq?: number): number {
    if (typeof currentSeq === 'number' && Number.isFinite(currentSeq)) {
      seqGate.sync(key || getSessionKey() || '', currentSeq)
    }
    return seqGate.highWater(key || getSessionKey() || '')
  }

  /* ── idle timer ───────────────────────────────────── */

  function clearStreamIdleTimer(): void {
    if (_streamIdleTimer) {
      clearTimeout(_streamIdleTimer)
      _streamIdleTimer = null
    }
  }

  function resetStreamIdleTimer(): void {
    clearStreamIdleTimer()
    if (!_isStreaming || _streamIdlePausedForApproval) return
    _streamIdleTimer = setTimeout(() => {
      if (_isStreaming && !_streamIdlePausedForApproval) {
        endStreaming()
        const seconds = Math.round(_streamIdleTimeoutMs / 1000)
        addMessage('error', `Response timed out — no events received for ${seconds}s`)
      }
    }, _streamIdleTimeoutMs)
  }

  function setStreamIdlePausedForApproval(paused: boolean): void {
    const nextPaused = !!paused
    const changed = _approvalPendingForCurrentSession !== nextPaused
    _streamIdlePausedForApproval = nextPaused
    _approvalPendingForCurrentSession = nextPaused
    if (_streamIdlePausedForApproval) {
      clearStreamIdleTimer()
      if (changed || _isStreaming) {
        applySessionRunState({
          run_status: 'approval_pending',
          active_task: { status: 'approval_pending', terminal_reason: 'tool_approval' },
        })
      }
    } else if (_isStreaming) {
      applySessionRunState({ run_status: 'running', active_task: { status: 'running' } })
      resetStreamIdleTimer()
    }
  }

  function applyRpcPolicy(
    policy: { webui_stream_idle_grace_ms?: unknown } | null | undefined,
  ): void {
    const raw = policy && policy.webui_stream_idle_grace_ms
    if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) {
      _streamIdleTimeoutMs = raw
    } else {
      _streamIdleTimeoutMs = DEFAULT_STREAM_IDLE_TIMEOUT_MS
    }
  }

  /* ── thinking indicator ───────────────────────────── */

  function showThinkingIndicator(): void {
    if (_thinkingEl || _thinkingDelayTimer) return
    if (isCompactInFlightForCurrentSession()) {
      diag('thinking.skip.compaction_in_flight', {})
      return
    }
    _thinkingStartTime = Date.now()
    _thinkingDelayTimer = setTimeout(showThinkingIndicatorNow, THINKING_DELAY_MS)
  }

  function showThinkingIndicatorNow(): void {
    _thinkingDelayTimer = null
    if (_streamBubble) {
      diag('thinking.skip.stream_bubble', {})
      return // content already arrived, skip
    }
    if (isCompactInFlightForCurrentSession()) {
      diag('thinking.defer.compaction_in_flight', {})
      _thinkingDelayTimer = setTimeout(showThinkingIndicatorNow, 150)
      return
    }
    if (routerScanActive()) {
      diag('thinking.defer.router_scan', {})
      _thinkingDelayTimer = setTimeout(showThinkingIndicatorNow, 150)
      return
    }

    const th = thread()
    if (!th) return
    const empty = th.querySelector('.chat-empty')
    if (empty) empty.remove()

    _thinkingEl = document.createElement('div')
    _thinkingEl.className = 'msg assistant thinking'
    _thinkingEl.setAttribute('role', 'status')
    _thinkingEl.setAttribute('aria-live', 'polite')
    _thinkingEl.dataset.sessionKey = _streamSessionKey || getSessionKey() || ''

    if (headerState.current.role !== 'assistant') {
      const header = document.createElement('div')
      header.className = 'msg-header'
      const roleLabel = document.createElement('span')
      roleLabel.className = 'role-label'
      roleLabel.textContent = displayRoleLabel('assistant')
      header.appendChild(roleLabel)
      _thinkingEl.appendChild(header)
    }

    const body = document.createElement('div')
    body.className = 'msg-body thinking-body'
    const status = document.createElement('div')
    status.className = 'thinking-status'

    const glyph = document.createElement('span')
    glyph.className = 'thinking-glyph'
    glyph.setAttribute('aria-hidden', 'true')
    glyph.textContent = '▸'

    const dots = document.createElement('div')
    dots.className = 'typing-indicator'
    for (let i = 0; i < 3; i++) {
      const dot = document.createElement('span')
      dot.className = 'dot'
      dots.appendChild(dot)
    }

    const elapsed = document.createElement('span')
    elapsed.className = 'thinking-elapsed'
    elapsed.setAttribute('aria-live', 'off')
    const elapsedMs = Date.now() - _thinkingStartTime
    const seconds = Math.floor(elapsedMs / 1000)
    const verbs = capVerbs()
    const verb = verbs[Math.floor(elapsedMs / CAP_DWELL_MS) % verbs.length]
    elapsed.textContent = `${verb} (${seconds}s)`

    const agent = document.createElement('span')
    agent.className = 'thinking-agent'
    agent.textContent = `${displayRoleLabel('assistant')} is thinking`

    status.appendChild(glyph)
    status.appendChild(dots)
    status.appendChild(agent)
    status.appendChild(elapsed)
    body.appendChild(status)
    _thinkingEl.appendChild(body)
    th.appendChild(_thinkingEl)
    diag('thinking.show', {})
    if (_autoScroll) scrollToBottom()

    _thinkingTimerInterval = setInterval(() => {
      if (!_thinkingEl) {
        if (_thinkingTimerInterval) clearInterval(_thinkingTimerInterval)
        return
      }
      const eMs = Date.now() - _thinkingStartTime
      const s = Math.floor(eMs / 1000)
      const verbs = capVerbs()
      const v = verbs[Math.floor(eMs / CAP_DWELL_MS) % verbs.length]
      const label = _thinkingEl.querySelector('.thinking-elapsed')
      if (label) label.textContent = `${v} (${s}s)`

      if (s >= THINKING_TTL_MS / 1000) {
        hideThinkingIndicator()
        addMessage('system', t('chat.stillWaiting'))
      }
    }, 1000)
  }

  function hideThinkingIndicator(): void {
    const hadThinking = !!_thinkingEl || !!_thinkingDelayTimer || !!_thinkingTimerInterval
    if (_thinkingDelayTimer) {
      clearTimeout(_thinkingDelayTimer)
      _thinkingDelayTimer = null
    }
    if (_thinkingTimerInterval) {
      clearInterval(_thinkingTimerInterval)
      _thinkingTimerInterval = null
    }
    if (_thinkingEl) {
      _thinkingEl.remove()
      _thinkingEl = null
    }
    if (hadThinking) diag('thinking.hide', {})
  }

  /* ── live thinking block — streamed model reasoning ────────────────────── */

  function appendThinkingDelta(text: string): void {
    if (!text || isAborted()) return
    if (!_isStreaming) startStreaming()
    // Real reasoning replaces the synthetic indicator.
    hideThinkingIndicator()
    // A collapsed block means its reasoning round is over (reply text already
    // started). New reasoning — e.g. between tool rounds — opens a FRESH block
    // so the user always sees live streaming while the model thinks.
    const needNewBlock =
      !_thinkingBlockDetails || !_thinkingBlockDetails.isConnected || !_thinkingBlockDetails.open
    if (needNewBlock) {
      const parts = createThinkingBlock({ open: true })
      const bubbleBody = _streamBubble?.isConnected
        ? _streamBubble.querySelector<HTMLElement>('.msg-body')
        : null
      if (bubbleBody) {
        // Mid-turn reasoning: ride inside the stream bubble so the block sits
        // chronologically after the text/tool segments already rendered.
        bubbleBody.appendChild(parts.details)
        _thinkingBlockRow = null
      } else {
        const th = thread()
        if (!th) return
        const row = document.createElement('div')
        row.className = 'msg assistant thinking-live'
        row.dataset.sessionKey = _streamSessionKey || getSessionKey() || ''
        const body = document.createElement('div')
        body.className = 'msg-body'
        body.appendChild(parts.details)
        row.appendChild(body)
        th.appendChild(row)
        _thinkingBlockRow = row
      }
      _thinkingBlockDetails = parts.details
      _thinkingBlockContent = parts.content
      _thinkingBlockRaw = ''
      diag('thinking.block.show', {})
    }
    _thinkingBlockRaw += text
    if (_thinkingBlockContent) _thinkingBlockContent.textContent = _thinkingBlockRaw
    if (_autoScroll) scrollToBottom()
  }

  function collapseLiveThinkingBlock(): void {
    // Reply text started (or the turn ended): fold this reasoning round away.
    // Later reasoning in the same turn opens a fresh block (appendThinkingDelta).
    if (_thinkingBlockDetails?.open) {
      _thinkingBlockDetails.open = false
      diag('thinking.block.collapse', {})
    }
  }

  function releaseLiveThinkingBlock(): void {
    // Turn is over: the row stays in the DOM until the history resync
    // reconciles it away (the persisted turn re-renders it via has_thinking).
    collapseLiveThinkingBlock()
    _thinkingBlockRow = null
    _thinkingBlockDetails = null
    _thinkingBlockContent = null
    _thinkingBlockRaw = ''
  }

  function removeLiveThinkingBlock(): void {
    if (_thinkingBlockRow?.parentNode) _thinkingBlockRow.remove()
    releaseLiveThinkingBlock()
  }

  /* ── awaiting-model hint + stream-active reveal ────── */

  function clearAwaitingModelHint(): void {
    if (_streamBubble) _streamBubble.classList.remove(AWAITING_MODEL_CLASS)
  }

  function markVisibleStreamEvent(kind: string): void {
    _lastVisibleStreamEvent = kind || ''
    if (_lastVisibleStreamEvent !== 'tool_result') clearAwaitingModelHint()
  }

  function showAwaitingModelHintAfterToolResult(): boolean {
    if (!_streamBubble || _lastVisibleStreamEvent !== 'tool_result') return false
    if (!_streamBubble.classList.contains(AWAITING_MODEL_CLASS)) {
      _streamBubble.classList.add(AWAITING_MODEL_CLASS)
      if (_autoScroll) scrollToBottom()
    }
    return true
  }

  function clearStreamActiveMarkReveal(): void {
    if (_streamActiveMarkTimer) {
      clearTimeout(_streamActiveMarkTimer)
      _streamActiveMarkTimer = null
    }
    _streamActiveMarkVisibleStartedAt = 0
    if (_streamBubble) _streamBubble.classList.remove(STREAM_ACTIVE_MARK_CLASS)
  }

  function beginStreamActiveMarkRevealWindow(): void {
    _streamActiveMarkVisibleStartedAt = Date.now()
    scheduleStreamActiveMarkReveal()
  }

  function maybeRevealStreamActiveMark(): boolean {
    if (!_isStreaming || !_streamBubble) return false
    const elapsedMs = _streamActiveMarkVisibleStartedAt
      ? Date.now() - _streamActiveMarkVisibleStartedAt
      : 0
    if (elapsedMs < STREAM_ACTIVE_MARK_DELAY_MS) return false
    _streamBubble.classList.add(STREAM_ACTIVE_MARK_CLASS)
    return true
  }

  function scheduleStreamActiveMarkReveal(): void {
    if (_streamActiveMarkTimer) clearTimeout(_streamActiveMarkTimer)
    const generation = _streamGeneration
    _streamActiveMarkTimer = setTimeout(() => {
      _streamActiveMarkTimer = null
      if (_streamGeneration !== generation) return
      maybeRevealStreamActiveMark()
    }, STREAM_ACTIVE_MARK_DELAY_MS)
  }

  /* ── stream lifecycle ─────────────────────────────── */

  function startStreaming(): void {
    diag('stream.start.before', {
      wasStreaming: _isStreaming,
      hadStreamBubble: !!_streamBubble,
      streamRawLen: _streamRaw.length,
    })
    _isStreaming = true
    _streamSessionKey = getSessionKey() || ''
    if (_streamSessionKey) liveStreamStateBySession.delete(_streamSessionKey)
    _streamGeneration += 1
    Markdown.resetStreamingHighlight?.()
    applySessionRunState({ run_status: 'running', active_task: { status: 'running' } })
    _streamRaw = ''
    _segments = []
    _activeTextSeg = null
    _activeTextRaw = ''
    _streamArtifacts = []
    _lastVisibleStreamEvent = ''
    _streamBubble = null
    _textBeforeSteer = ''
    _autoScroll = true
    const th = thread()
    if (th) th.setAttribute('aria-busy', 'true')
    updateSendButton()
    resetStreamIdleTimer()
    diag('stream.start.after', {})
  }

  function ensureStreamBubble(): HTMLElement {
    diag('stream.ensure.start', {
      hadStreamBubble: !!_streamBubble,
      streamRawLen: _streamRaw.length,
      activeTextRawLen: _activeTextRaw.length,
    })
    hideThinkingIndicator()
    collapseLiveThinkingBlock()
    routerFxSettleForOutput()
    if (!_streamBubble) {
      const th = thread()
      const empty = th?.querySelector('.chat-empty')
      if (empty) empty.remove()

      _streamBubble = document.createElement('div')
      _streamBubble.className = 'msg assistant streaming'
      _streamBubble.setAttribute('data-history-role', 'assistant')
      _streamBubble.setAttribute('aria-live', 'polite')
      _streamBubble.dataset.sessionKey = _streamSessionKey || getSessionKey() || ''
      _streamBubble.dataset.streamSessionKey = _streamSessionKey || getSessionKey() || ''

      // Day separator for streaming bubbles (use current time as timestamp)
      const now = new Date().toISOString()
      const day = dayKey(now)
      if (day && day !== headerState.current.day && th) {
        const sep = document.createElement('div')
        sep.className = 'chat-day-sep'
        sep.innerHTML = `<span>${dayLabel(day)}</span>`
        th.insertBefore(sep, null)
        headerState.current.day = day
        headerState.current.role = ''
      }

      const sameGroup = headerState.current.role === 'assistant'
      if (!sameGroup) {
        _streamBubble.innerHTML = `
          <div class="msg-header">
            <span class="role-label">${esc(displayRoleLabel('assistant'))}</span>
            <span class="msg-time"></span>
          </div>
          <div class="msg-body"></div>`
        headerState.current.role = 'assistant'
      } else {
        _streamBubble.innerHTML = `<div class="msg-body"></div>`
      }

      if (th) th.appendChild(_streamBubble)
      beginStreamActiveMarkRevealWindow()

      newTextSegment()
      diag('stream.bubble.created', {})
    }
    maybeRevealStreamActiveMark()
    return _streamBubble
  }

  function newTextSegment(): HTMLElement {
    const bubble = _streamBubble as HTMLElement
    const body = bubble.querySelector('.msg-body') as HTMLElement
    const seg = document.createElement('div')
    seg.className = 'msg-text-seg'
    seg.setAttribute('data-seg', String(_segments.length))
    body.appendChild(seg)
    _activeTextSeg = seg
    _activeTextRaw = ''
    _segments.push({ type: 'text', raw: '', el: seg })
    return seg
  }

  function appendDelta(text: string): void {
    if (isAborted()) return
    diag('stream.delta.start', {
      len: text ? text.length : 0,
      wasStreaming: _isStreaming,
      hasStreamBubble: !!_streamBubble,
    })
    if (!_isStreaming) startStreaming()
    ensureStreamBubble()
    markVisibleStreamEvent('text_delta')
    _streamRaw += text
    _activeTextRaw += text
    const lastSeg = _segments[_segments.length - 1]
    if (lastSeg && lastSeg.type === 'text') lastSeg.raw = _activeTextRaw

    // First delta: render immediately; subsequent deltas batch via rAF.
    if (!_renderRafId && _activeTextRaw.length === text.length) {
      _renderDirty = true
      flushRender()
    } else {
      _renderDirty = true
      if (!_renderRafId) {
        _renderRafId = requestAnimationFrame(flushRender)
      }
    }
    diag('stream.delta.queued', {
      streamRawLen: _streamRaw.length,
      activeTextRawLen: _activeTextRaw.length,
    })
  }

  function flushPendingTextSegment(): void {
    if (!_renderDirty) return
    if (_renderRafId) {
      cancelAnimationFrame(_renderRafId)
      _renderRafId = null
    }
    flushRender()
  }

  function flushRender(): void {
    _renderRafId = null
    if (!_renderDirty || !_streamBubble) {
      diag('stream.flush.skip', {
        renderDirty: !!_renderDirty,
        hasStreamBubble: !!_streamBubble,
      })
      _renderDirty = false
      return
    }
    if (_activeTextSeg && _activeTextRaw) {
      const source = stripProtocolTextLeak(
        stripDirectiveTags(stripGeneratedArtifactMarkers(_activeTextRaw)),
      )
      _activeTextSeg.innerHTML = Markdown.render(source)
      Markdown.bindCopy(_activeTextSeg)
      if (Markdown.bindStreamingHighlight) Markdown.bindStreamingHighlight(_activeTextSeg, source)
      else Markdown.bindHighlight?.(_activeTextSeg)
    }
    _renderDirty = false
    if (_autoScroll) scrollToBottom()
    diag('stream.flush.done', {
      streamRawLen: _streamRaw.length,
      activeTextRawLen: _activeTextRaw.length,
    })
  }

  function endStreaming(opts?: { reason?: string }): void {
    const reason = opts && opts.reason
    const wasAborted = reason === 'aborted'
    diag('stream.end.start', {
      reason: reason || '',
      wasAborted,
      hasStreamBubble: !!_streamBubble,
      streamRawLen: _streamRaw.length,
    })
    hideThinkingIndicator()
    releaseLiveThinkingBlock()
    cancelPendingRouterFxScan('stream_end')
    clearAwaitingModelHint()
    _lastVisibleStreamEvent = ''
    clearHistorySyncTimer()
    if (_renderRafId) {
      cancelAnimationFrame(_renderRafId)
      _renderRafId = null
    }
    _renderDirty = false
    Markdown.resetStreamingHighlight?.()
    clearStreamIdleTimer()
    clearStreamActiveMarkReveal()
    _streamIdlePausedForApproval = false
    _approvalPendingForCurrentSession = false
    const th = thread()
    if (_streamBubble) {
      _streamBubble.classList.remove('streaming')
      const cleanedText = stripProtocolTextLeak(
        stripDirectiveTags(stripGeneratedArtifactMarkers(_streamRaw)),
      ).trim()

      const SENTINELS = ['NO_REPLY', 'HEARTBEAT_OK']
      if (!wasAborted && SENTINELS.includes(cleanedText)) {
        diag('stream.end.remove.sentinel', { cleanedText })
        _streamBubble.remove()
        _streamBubble = null
        _isStreaming = false
        if (_streamSessionKey) liveStreamStateBySession.delete(_streamSessionKey)
        _streamSessionKey = ''
        _streamRaw = ''
        _segments = []
        _activeTextSeg = null
        _activeTextRaw = ''
        _streamArtifacts = []
        updateSendButton()
        return
      }

      if (wasAborted && !cleanedText) {
        diag('stream.end.remove.aborted_empty', {})
        _streamBubble.remove()
        _streamBubble = null
        _isStreaming = false
        if (_streamSessionKey) liveStreamStateBySession.delete(_streamSessionKey)
        _streamSessionKey = ''
        _streamRaw = ''
        _segments = []
        _activeTextSeg = null
        _activeTextRaw = ''
        _streamArtifacts = []
        if (th) th.setAttribute('aria-busy', 'false')
        updateSendButton()
        return
      }
      stampHistoryElement(_streamBubble, '', 'assistant', cleanedText)
      markPendingFinalizedAssistantBubble(_streamBubble, cleanedText)

      // Final render: render each text segment with its own content.
      renderFinalTextSegments()

      const body = _streamBubble.querySelector('.msg-body') as HTMLElement | null
      if (wasAborted && body && !body.querySelector('.msg-interrupt-mark')) {
        const mark = document.createElement('span')
        mark.className = 'msg-interrupt-mark'
        mark.textContent = 'interrupted'
        body.appendChild(mark)
      }

      pushMessage({
        role: 'assistant',
        text: cleanedText,
        ts: new Date().toISOString(),
        artifacts: _streamArtifacts.slice(),
        ...(wasAborted ? { interrupted: true } : {}),
      })

      if (body)
        body
          .querySelectorAll('.chat-tools-collapse--running')
          .forEach((el) => el.classList.remove('chat-tools-collapse--running'))

      attachHoverActions(_streamBubble, 'assistant')
    }
    _isStreaming = false
    routerFxStaticizeCompletedStrips(_streamSessionKey || getSessionKey() || '')
    if (_streamSessionKey) liveStreamStateBySession.delete(_streamSessionKey)
    _streamBubble = null
    _streamSessionKey = ''
    _textBeforeSteer = ''
    _streamRaw = ''
    _segments = []
    _activeTextSeg = null
    _activeTextRaw = ''
    _streamArtifacts = []
    if (th) th.setAttribute('aria-busy', 'false')
    updateSendButton()
    diag('stream.end.done', { reason: reason || '', wasAborted })
  }

  function renderFinalTextSegments(): void {
    for (const seg of _segments) {
      if (seg.type !== 'text' || !seg.el) continue
      const segText = stripProtocolTextLeak(
        stripDirectiveTags(stripGeneratedArtifactMarkers(seg.raw)),
      ).trim()
      if (segText) {
        seg.el.innerHTML = Markdown.render(segText)
        Markdown.bindCopy(seg.el)
        Markdown.bindHighlight?.(seg.el)
      } else {
        seg.el.remove()
      }
    }
  }

  /* ── mid-turn steering (session.event.steering) ───────────────────────── */

  /**
   * A message the user sent was taken by the running turn. Close the live
   * bubble where it stands, show the message below it, and let the rest of
   * the turn stream into a new bubble under the message: the order
   * `chat.history` shows once the turn ends (work before, message, work
   * after).
   */
  function splitStreamAtSteer(text: string, messageId = ''): void {
    if (!_isStreaming) return
    flushPendingTextSegment()
    Markdown.resetStreamingHighlight?.()
    hideThinkingIndicator()
    if (_streamBubble) {
      _streamBubble.classList.remove('streaming')
      renderFinalTextSegments()
      attachHoverActions(_streamBubble, 'assistant')
    }
    _textBeforeSteer += _streamRaw
    _streamBubble = null
    _streamRaw = ''
    _segments = []
    _activeTextSeg = null
    _activeTextRaw = ''
    if (text) {
      const row = addMessage('user', text, new Date().toISOString())
      if (row) stampHistoryElement(row, messageId, 'user', text)
    }
    if (_autoScroll) scrollToBottom()
    diag('stream.steer.split', { messageId, beforeLen: _textBeforeSteer.length })
  }

  /* ── reconcile final stream text ──────────────────── */

  function replaceStreamText(finalText: string): void {
    if (!_isStreaming) startStreaming()
    ensureStreamBubble()
    markVisibleStreamEvent('text_delta')
    if (!_streamBubble) {
      _streamRaw = finalText
      return
    }
    const body = _streamBubble.querySelector('.msg-body') as HTMLElement | null
    if (body) body.innerHTML = ''
    _streamRaw = finalText
    _segments = []
    _activeTextSeg = null
    _activeTextRaw = ''
    newTextSegment()
    _activeTextRaw = finalText
    const lastSeg = _segments[_segments.length - 1]
    if (lastSeg && lastSeg.type === 'text') lastSeg.raw = finalText
    _renderDirty = true
    flushRender()
    artifactRenderer.renderStreamArtifacts()
  }

  function reconcileFinalStreamText(finalText: string): void {
    // After a steer the bubbles above the steered message already show the
    // start of the turn's text.
    if (_textBeforeSteer && finalText.startsWith(_textBeforeSteer)) {
      finalText = finalText.slice(_textBeforeSteer.length)
    }
    if (!finalText || finalText === _streamRaw) return
    if (_streamRaw && finalText.startsWith(_streamRaw)) {
      appendDelta(finalText.slice(_streamRaw.length))
      return
    }
    const textOnly = _segments.every((seg) => seg.type === 'text')
    if (!_streamRaw || textOnly) {
      replaceStreamText(finalText)
      return
    }
    _streamRaw = finalText
  }

  /* ── park / restore / clear view-local state ───────── */

  function hasViewLocalStreamState(): boolean {
    return !!(
      _isStreaming ||
      _streamBubble ||
      _streamRaw ||
      _segments.length ||
      _activeTextRaw ||
      _streamArtifacts.length ||
      currentSessionLiveRouterStrips(_streamSessionKey || getSessionKey() || '').length ||
      _thinkingEl ||
      _thinkingDelayTimer ||
      _thinkingBlockRow
    )
  }

  function parkCurrentSessionStreamState(reason: string): boolean {
    const key = _streamSessionKey || getSessionKey() || ''
    const routerStrips = currentSessionLiveRouterStrips(key)
    const liveUserAnchor = currentSessionLiveUserAnchor(key)
    if (!key || !hasViewLocalStreamState()) {
      clearViewLocalStreamState(reason)
      return false
    }
    flushPendingTextSegment()
    const state: ParkedStreamState = {
      isStreaming: _isStreaming,
      streamBubble: _streamBubble,
      streamSessionKey: key,
      streamRaw: _streamRaw,
      liveUserAnchor,
      segments: _segments,
      activeTextSeg: _activeTextSeg,
      activeTextRaw: _activeTextRaw,
      streamArtifacts: _streamArtifacts.slice(),
      lastVisibleStreamEvent: _lastVisibleStreamEvent,
      routerStrips,
      streamGeneration: _streamGeneration,
      autoScroll: _autoScroll,
      pendingFinalizedAssistantBubble: _pendingFinalizedAssistantBubble,
      pendingFinalizedAssistantFallbackId: _pendingFinalizedAssistantFallbackId,
    }
    liveStreamStateBySession.set(key, state)
    hideThinkingIndicator()
    removeLiveThinkingBlock()
    clearHistorySyncTimer()
    if (_renderRafId) {
      cancelAnimationFrame(_renderRafId)
      _renderRafId = null
    }
    _renderDirty = false
    Markdown.resetStreamingHighlight?.()
    clearStreamIdleTimer()
    _streamIdlePausedForApproval = false
    _approvalPendingForCurrentSession = false
    if (_streamBubble) _streamBubble.remove()
    routerStrips.forEach((el) => {
      routerFxPauseScanTimers(el)
      if (el.parentNode) el.remove()
    })
    if (liveUserAnchor && liveUserAnchor.parentNode) liveUserAnchor.remove()
    _isStreaming = false
    _streamBubble = null
    _streamSessionKey = ''
    _streamRaw = ''
    _segments = []
    _activeTextSeg = null
    _activeTextRaw = ''
    _streamArtifacts = []
    _lastVisibleStreamEvent = ''
    const th = thread()
    if (th) th.setAttribute('aria-busy', 'false')
    updateSendButton()
    diag('stream.view_state_parked', {
      reason: reason || '',
      sessionKey: key,
      streamRawLen: state.streamRaw.length,
      hasStreamBubble: !!state.streamBubble,
      hasLiveUserAnchor: !!state.liveUserAnchor,
      routerStripCount: routerStrips.length,
    })
    return true
  }

  function restoreLiveStreamStateForSession(key: string): boolean {
    const sessionKey = key || getSessionKey() || ''
    const state = liveStreamStateBySession.get(sessionKey)
    if (!state || state.streamSessionKey !== sessionKey) return false
    liveStreamStateBySession.delete(sessionKey)
    _isStreaming = !!state.isStreaming
    _streamBubble = state.streamBubble || null
    _streamSessionKey = state.streamSessionKey || sessionKey
    _streamRaw = state.streamRaw || ''
    _segments = Array.isArray(state.segments) ? state.segments : []
    _activeTextSeg = state.activeTextSeg || null
    _activeTextRaw = state.activeTextRaw || ''
    _streamArtifacts = Array.isArray(state.streamArtifacts) ? state.streamArtifacts.slice() : []
    _lastVisibleStreamEvent = state.lastVisibleStreamEvent || ''
    _streamGeneration = Math.max(_streamGeneration, state.streamGeneration || 0)
    _autoScroll = state.autoScroll !== false
    _pendingFinalizedAssistantBubble = state.pendingFinalizedAssistantBubble || null
    _pendingFinalizedAssistantFallbackId = state.pendingFinalizedAssistantFallbackId || ''
    const liveUserAnchor = state.liveUserAnchor || null
    const routerStrips = Array.isArray(state.routerStrips) ? state.routerStrips : []
    const th = thread()
    if (th && liveUserAnchor && !liveUserAnchor.isConnected) {
      th.appendChild(liveUserAnchor)
    }
    if (_streamBubble) {
      _streamBubble.dataset.sessionKey = sessionKey
      _streamBubble.dataset.streamSessionKey = sessionKey
      if (th && !_streamBubble.isConnected) th.appendChild(_streamBubble)
    }
    if (_lastVisibleStreamEvent !== 'tool_result') clearAwaitingModelHint()
    if (routerFxDock()) {
      routerStrips.forEach((el) => {
        el.dataset.sessionKey = sessionKey
        if (!el.isConnected) {
          insertLiveRouterStripForAnchor(el, liveUserAnchor, _streamBubble)
        }
        routerFxResumeLiveStrip(el)
      })
    }
    if (th) th.setAttribute('aria-busy', _isStreaming ? 'true' : 'false')
    if (_isStreaming) {
      applySessionRunState({ run_status: 'running', active_task: { status: 'running' } })
      resetStreamIdleTimer()
    }
    updateSendButton()
    diag('stream.view_state_restored', {
      sessionKey,
      streamRawLen: _streamRaw.length,
      hasStreamBubble: !!_streamBubble,
      hasLiveUserAnchor: !!liveUserAnchor,
      routerStripCount: routerStrips.length,
    })
    return true
  }

  /**
   * Forget the live view parked for `key` (its turn ended while the session
   * was off-screen), so a later visit starts from history instead of a bubble
   * that is still marked streaming. Nothing parked is a no-op.
   */
  function discardParkedStreamState(key: string): boolean {
    const state = liveStreamStateBySession.get(key)
    if (!state) return false
    liveStreamStateBySession.delete(key)
    state.routerStrips.forEach((el) => routerFxPauseScanTimers(el))
    diag('stream.parked_state_discarded', {
      sessionKey: key,
      hadStreamBubble: !!state.streamBubble,
      streamRawLen: state.streamRaw.length,
    })
    return true
  }

  function clearViewLocalStreamState(reason: string): void {
    const hadStreamBubble = !!_streamBubble
    const hadPendingFinalized = !!_pendingFinalizedAssistantBubble
    const routerStrips = currentSessionLiveRouterStrips(_streamSessionKey || getSessionKey() || '')
    hideThinkingIndicator()
    removeLiveThinkingBlock()
    cancelPendingRouterFxScan(reason || 'clear_view_state')
    clearHistorySyncTimer()
    if (_renderRafId) {
      cancelAnimationFrame(_renderRafId)
      _renderRafId = null
    }
    _renderDirty = false
    Markdown.resetStreamingHighlight?.()
    clearStreamIdleTimer()
    _streamIdlePausedForApproval = false
    _approvalPendingForCurrentSession = false
    if (_streamBubble) _streamBubble.remove()
    routerStrips.forEach((el) => {
      routerFxPauseScanTimers(el)
      if (el.parentNode) el.remove()
    })
    clearPendingFinalizedAssistantBubble()
    _pendingFinalizedAssistantBubble = null
    _pendingFinalizedAssistantFallbackId = ''
    if (_streamSessionKey) liveStreamStateBySession.delete(_streamSessionKey)
    _isStreaming = false
    _streamBubble = null
    _streamSessionKey = ''
    _streamRaw = ''
    _segments = []
    _activeTextSeg = null
    _activeTextRaw = ''
    _streamArtifacts = []
    _lastVisibleStreamEvent = ''
    _streamGeneration += 1
    const th = thread()
    if (th) th.setAttribute('aria-busy', 'false')
    updateSendButton()
    diag('stream.view_state_cleared', {
      reason: reason || '',
      hadStreamBubble,
      hadPendingFinalized,
      routerStripCount: routerStrips.length,
    })
  }

  /* ── scroll ───────────────────────────────────────── */

  function scrollToBottom(): void {
    const th = thread()
    // Initial history and the session subscription are hydrated as one hidden
    // transaction. Replayed text/tool/artifact/router frames all reach this
    // shared seam; suppress their incremental writes until the entry barrier
    // positions the completed transcript once and exposes it.
    if (th && th.dataset.historyReady !== 'false') {
      th.scrollTop = th.scrollHeight
      _autoScroll = true
      _lastScrollTop = th.scrollTop
    }
  }

  function updateAutoScrollFromThread(): void {
    // a manual scroll away from the tail pauses following;
    // returning within 60px resumes it. This prevents streaming deltas from
    // fighting a user who has moved up to read an earlier part of the answer.
    // Once paused, only a move down resumes: the first ticks up are still
    // inside the 60px (see `pauseAutoScrollForWheel`).
    const th = thread()
    if (!th) return
    const gap = th.scrollHeight - th.scrollTop - th.clientHeight
    const movedDown = th.scrollTop > _lastScrollTop
    _lastScrollTop = th.scrollTop
    if (gap >= AUTO_SCROLL_BOTTOM_GAP_PX) _autoScroll = false
    else if (movedDown) _autoScroll = true
  }

  /**
   * A wheel up pauses following the moment it happens. Judged by distance
   * alone, a tick shorter than the 60px gap still counted as following, so the
   * next change to the transcript pinned it back to the tail and a slow scroll
   * up never got away.
   */
  function pauseAutoScrollForWheel(e: WheelEvent): void {
    const th = thread()
    if (!th || e.deltaY >= 0 || e.ctrlKey || th.scrollTop <= 0) return
    // A block with its own scroll takes the wheel until it reaches its top.
    let node = e.target instanceof Element ? e.target : null
    for (; node && node !== th; node = node.parentElement) {
      if (node.scrollTop > 0) return
    }
    _autoScroll = false
  }

  /**
   * Re-arm tail following.
   *
   * `_autoScroll` is controller state, and the controller outlives a session
   * switch. Without this, a reader who had scrolled up in session A carried
   * `false` into session B, where it suppressed BOTH the reveal-time pin
   * (`revealTranscriptIfSettled`) and the history renderer's tail positioning —
   * so B opened stranded mid-transcript, at a scroll offset that belonged to a
   * different conversation. A session switch always starts at the tail.
   */
  function resetAutoScroll(): void {
    _autoScroll = true
  }

  /* ── web_search provider badge ──────────────────────── */

  function refreshRunningSearchProviderBadges(provider: string): void {
    // re-inject the badge onto every still-running web_search
    // card so a provider learned late still labels the in-flight card.
    const p = String(provider || '').trim()
    const th = thread()
    if (!th || !p) return
    th.querySelectorAll(
      '.chat-tools-collapse--running[data-tool-name="web_search"] .chat-tools-summary',
    ).forEach((summary) => toolRenderer.injectProviderBadge(summary, p))
  }

  function setSearchProvider(provider: string, options: { refreshRunning?: boolean } = {}): void {
    const p = String(provider || '').trim()
    if (!p) return
    _searchProvider = p
    if (options.refreshRunning !== false) refreshRunningSearchProviderBadges(p)
  }

  /* ── tool-activity renderer (/ 7681-7815, tools.ts) ──── */

  const toolRenderer: ToolRenderer = createToolRenderer({
    ensureStreamBubble,
    markVisibleStreamEvent,
    flushPendingTextSegment,
    newTextSegment,
    scrollToBottom,
    getAutoScroll: () => _autoScroll,
    pushSegment: (seg) => _segments.push({ type: seg.type, raw: '', el: seg.el }),
    getSearchProvider: () => _searchProvider,
    setSearchProvider,
    getSessionKey: () => _streamSessionKey || getSessionKey() || '',
    addMessage: addMessageWithOptions,
    pushMessage,
    openModal,
    sendUserAnswer: deps.sendUserAnswer,
    harnessCard: deps.harnessCard,
    toolRowActions: deps.toolRowActions,
    workspaceWrite: deps.workspaceWrite,
    diag,
  })

  /* ── artifact renderer (, artifacts.ts) ──────────────── */

  const artifactRenderer: ArtifactRenderer = createArtifactRenderer({
    ensureStreamBubble,
    markVisibleStreamEvent,
    scrollToBottom,
    getAutoScroll: () => _autoScroll,
    getStreamBubble: () => _streamBubble,
    pushStreamArtifact: (artifact) => _streamArtifacts.push(artifact),
    getStreamArtifacts: () => _streamArtifacts,
    getSessionKey: () => _streamSessionKey || getSessionKey() || '',
    getAuthToken,
    esc,
    toast,
    diag,
    mountCharts: deps.mountCharts,
    resolveTicket: deps.resolveTicket,
  })

  /* ── compaction renderer (, compaction.ts) ── */

  // is `el` the current session's live stream bubble
  // (the compaction separator's placement anchor).
  function isCurrentSessionStreamBubble(el: HTMLElement | null): boolean {
    if (!el || el !== _streamBubble) return false
    const currentKey = getSessionKey() || ''
    const streamKey = _streamSessionKey || el.dataset.streamSessionKey || ''
    return (
      !!currentKey &&
      streamKey === currentKey &&
      (!el.dataset.streamSessionKey || el.dataset.streamSessionKey === currentKey)
    )
  }

  compactionRenderer = createCompactionRenderer({
    thread,
    getSessionKey: () => getSessionKey() || '',
    esc,
    getStreamBubble: () => _streamBubble,
    isStreaming: () => _isStreaming,
    isCurrentSessionStreamBubble,
    getAutoScroll: () => _autoScroll,
    scrollToBottom,
    getHistoryCompactionSummaries: deps.getHistoryCompactionSummaries ?? (() => []),
    updateSendButton,
    hideThinkingIndicator,
    showThinkingIndicator,
    // Wire the compaction toast into the composed router-fx renderer's
    // compaction-turn suppression .
    suppressRouterFxForCompaction: (payload) => routerFxRenderer.suppressForCompaction(payload),
    scheduleHistorySync,
    schedulePendingDrainAfterTerminal: deps.schedulePendingDrainAfterTerminal ?? (() => {}),
    popAllPendingIntoComposer: deps.popAllPendingIntoComposer ?? (() => false),
    pendingQueueLength: deps.pendingQueueLength ?? (() => 0),
    toast,
    diag,
  })

  return {
    // seq
    acceptStreamSeq,
    syncLastStreamSeqFromSession,
    resetStreamSeq,
    // idle timer
    resetStreamIdleTimer,
    clearStreamIdleTimer,
    setStreamIdlePausedForApproval,
    applyRpcPolicy,
    // thinking
    showThinkingIndicator,
    hideThinkingIndicator,
    appendThinkingDelta,
    getLiveThinkingBlock: () => _thinkingBlockRow,
    // hints
    markVisibleStreamEvent,
    showAwaitingModelHintAfterToolResult,
    clearStreamActiveMarkReveal,
    // lifecycle
    startStreaming,
    ensureStreamBubble,
    appendDelta,
    flushRender,
    flushPendingTextSegment,
    endStreaming,
    reconcileFinalStreamText,
    splitStreamAtSteer,
    getStreamBubble: () => _streamBubble,
    getThinkingIndicator: () => _thinkingEl,
    getCurrentSessionLiveUserAnchor: (key = getSessionKey() || '') =>
      currentSessionLiveUserAnchor(key),
    getPendingFinalizedAssistantBubble: () => _pendingFinalizedAssistantBubble,
    isPendingFinalizedAssistantBubble,
    clearPendingFinalizedAssistantBubble,
    // park/restore/clear
    parkCurrentSessionStreamState,
    restoreLiveStreamStateForSession,
    discardParkedStreamState,
    clearViewLocalStreamState,
    hasViewLocalStreamState,
    // scroll
    scrollToBottom,
    updateAutoScrollFromThread,
    pauseAutoScrollForWheel,
    resetAutoScroll,
    isAutoScrollEnabled: () => _autoScroll,
    // tool activity + subagent disclosure (Task 4 — tools.ts)
    appendToolCall: toolRenderer.appendToolCall,
    appendToolResult: toolRenderer.appendToolResult,
    settleToolResultCard: toolRenderer.settleToolResultCard,
    reconstructToolCalls: toolRenderer.reconstructToolCalls,
    appendSubagentCompletion: toolRenderer.appendSubagentCompletion,
    setSearchProvider,
    // artifacts (Task 5 — artifacts.ts)
    appendArtifact: artifactRenderer.appendArtifact,
    renderArtifacts: artifactRenderer.renderArtifacts,
    renderStreamArtifacts: artifactRenderer.renderStreamArtifacts,
    downloadArtifact: artifactRenderer.downloadArtifact,
    // router-fx (Task 6 — routerFx.ts). The live entry point routes the
    // `session.event.router_decision` event; the rest serves send/history/
    // compaction integrations.
    handleRouterDecision: routerFxRenderer.handleRouterDecision,
    buildRouterFxFromUsage: routerFxRenderer.buildRouterFxFromUsage,
    prepareHistoryRouterFx: routerFxRenderer.prepareHistoryRouterFx,
    reconcileHistoryRouterFx: routerFxRenderer.reconcileHistoryRouterFx,
    finishHistoryRouterFx: routerFxRenderer.finishHistoryRouterFx,
    flushPendingRouterDecisions: routerFxRenderer.flushPendingRouterDecisions,
    cachePendingRouterDecision: routerFxRenderer.cachePendingRouterDecision,
    scheduleRouterFxBeginScan: routerFxRenderer.scheduleBeginScan,
    suppressRouterFxForCompaction: routerFxRenderer.suppressForCompaction,
    clearRouterFxVisuals: routerFxRenderer.clearRouterFxVisuals,
    routerFxRegistry,
    routerFxPref,
    // config refresh re-hydrates the browser-local router
    // visual preference.
    reloadRouterFxPreference: (): boolean => {
      routerFxLoadPref(routerFxPref)
      if (!routerFxPref.enabled) {
        routerFxRenderer.clearRouterFxVisuals('preference_disabled_external_refresh')
      }
      return routerFxPref.enabled
    },
    // the "Visual effects" toolbar toggle writes the live
    // `_routerFx.enabled` and persists it. Ownership of the pref mutation stays
    // in the controller (this module owns `routerFxPref`), so the toolbar calls
    // this rather than mutating the object across the component boundary. The
    // live router engine reads `pref.enabled` off this SAME object.
    setRouterFxEnabled: (enabled: boolean): void => {
      routerFxPref.enabled = enabled
      routerFxSavePref(routerFxPref)
      if (enabled) scheduleHistorySync()
      else routerFxRenderer.clearRouterFxVisuals('preference_disabled')
    },
    // compaction (Task 7 — compaction.ts). `showCompactionToast` is the live
    // entry point routed by `session.event.compaction`; the rest is the history/
    // separator/in-flight surface the history renderer + send flow drive.
    showCompactionToast: compactionRenderer.showCompactionToast,
    syncCompactionSeparator: compactionRenderer.syncCompactionSeparator,
    hideCompactionSeparator: compactionRenderer.hideCompactionSeparator,
    renderCompactionSummarySeparators: compactionRenderer.renderCompactionSummarySeparators,
    clearCompactionSummarySeparators: compactionRenderer.clearCompactionSummarySeparators,
    setCompactInFlight: compactionRenderer.setCompactInFlight,
    settleCompactInFlight: compactionRenderer.settleCompactInFlight,
    isCompactInFlightForCurrentSession: compactionRenderer.isCompactInFlightForCurrentSession,
    // introspection (for the transcript controller + tests)
    isStreaming: (): boolean => _isStreaming,
    streamSessionKey: (): string => _streamSessionKey,
    streamGeneration: (): number => _streamGeneration,
    scheduleHistorySync,
  }
}

export type StreamController = ReturnType<typeof createStreamController>
