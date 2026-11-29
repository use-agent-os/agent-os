import {
  useIsMutating,
  useMutation,
  useMutationState,
  useQuery,
  useQueryClient,
  type MutationState,
} from '@tanstack/react-query'
import { useCallback, useEffect, useState } from 'react'
import { useRpc } from '@/app/providers'
import {
  browserFailure,
  HISTORY_METHOD,
  NAVIGATE_METHOD,
  normalizeAddress,
  normalizeSnapshot,
  normalizeStatus,
  SELECT_TAB_METHOD,
  SNAPSHOT_METHOD,
  START_METHOD,
  STATUS_METHOD,
  type BrowserFailure,
  type BrowserSnapshot,
  type BrowserStatus,
} from './browser-view'
import { useGatewayMethods, usePageVisible } from './gateway-methods'

// The browser view's state machine, once for every console: the status and
// snapshot queries, the watch rule that decides when they run, the actions
// (start, navigate, history, tab select), the address field's rules, and the
// one ladder that turns all of it into the screen to show (`phase`). No UI
// and no copy: each console words and draws every phase itself.

/** How often the page image refreshes while the view is watched. */
export const SNAPSHOT_INTERVAL_MS = 2_000
/** How often a stopped browser is checked for an agent having started it, while watched. */
export const STATUS_INTERVAL_MS = 8_000
/** The longest wait between two reads of a picture that keeps failing. */
export const SNAPSHOT_BACKOFF_MAX_MS = 30_000

/**
 * The wait before the next picture read after `failures` failed reads in a
 * row: the regular interval, doubled for each failure, up to the maximum. A
 * browser that keeps refusing is not asked every two seconds forever.
 */
export function snapshotDelay(failures: number): number {
  if (failures <= 0) return SNAPSHOT_INTERVAL_MS
  return Math.min(SNAPSHOT_BACKOFF_MAX_MS, SNAPSHOT_INTERVAL_MS * 2 ** failures)
}

/**
 * Failed picture reads in a row, per snapshot query (one per client and
 * session). Kept by the query object, so the count lasts exactly as long as
 * the query: through a view that is away a moment (the query is kept for
 * its gcTime), and gone once the cache drops the query.
 */
const snapshotFailures = new WeakMap<object, number>()

/**
 * The screen to show, in ladder order. The first six come before any page
 * is drawn; the last five are a running browser, drawn with its toolbar.
 */
export type BrowserPhase =
  /** No session is bound: say a conversation must be open. No request is made. */
  | 'no_session'
  /** The gateway has no browser view (not advertised, or METHOD_NOT_FOUND). No request is made. */
  | 'outdated'
  /** The first status read is in flight (or waiting to be watched). */
  | 'loading'
  /**
   * The status read failed and there is no usable status: `statusError` holds
   * the message; offer `retryStatus`. A re-read that fails under a page on
   * screen of a browser last known to run keeps that page instead.
   */
  | 'error'
  /** The browser tool is turned off in the config. */
  | 'disabled'
  /** The browser engine is not installed: `installCommand` is the command to show. */
  | 'not_installed'
  /** Attach mode is configured but not confirmed. */
  | 'attach_unconfirmed'
  /** No browser runs for the session: offer `start` when `status.canStart`. */
  | 'not_running'
  /** Running, on an empty or `about:blank` page. */
  | 'blank'
  /** Running, with a picture of the page in `frameSrc`. */
  | 'frame'
  /** Running, but the gateway withheld the picture (`snapshot.withheld`, e.g. a private address). */
  | 'withheld'
  /** Running, and the snapshot read failed before any picture: `refreshError`, offer `refresh`. */
  | 'frame_error'
  /** Running, the first picture is on its way. */
  | 'frame_pending'

/** The phases of a running browser: the view draws its toolbar, tabs and stage. */
export const RUNNING_PHASES: ReadonlySet<BrowserPhase> = new Set([
  'blank',
  'frame',
  'withheld',
  'frame_error',
  'frame_pending',
])

/** What `browserPhase` reads: the bound session and the two queries' state. */
export interface BrowserPhaseInput {
  sessionKey: string | null
  /** The gateway advertises `browser.status`, or advertises no method list at all. */
  advertised: boolean
  status: { isPending: boolean; error: unknown; data: BrowserStatus | undefined }
  snapshot: { error: unknown; data: BrowserSnapshot | undefined }
}

/** The state ladder: the one place it is written. Pure. */
export function browserPhase(input: BrowserPhaseInput): BrowserPhase {
  if (input.sessionKey === null) return 'no_session'
  if (!input.advertised) return 'outdated'
  const { status, snapshot } = input
  const current = snapshot.data?.running ? snapshot.data : undefined
  if (status.error) {
    if (browserFailure(status.error) === 'outdated') return 'outdated'
    // A failed re-read (a picture failed, or the engine hung on a page) does
    // not throw away a page on screen while the last status read says the
    // browser runs: the page stays, marked not updating by its own failed
    // read, and the reads go on at their backed-off pace. The error screen is
    // for no usable status at all.
    if (!(status.data?.running && current)) return 'error'
  }
  if (status.isPending || !status.data) return 'loading'
  const info = status.data
  if (!info.enabled) return 'disabled'
  if (!info.installed) return 'not_installed'
  if (!info.attachConfirmed) return 'attach_unconfirmed'
  if (!info.running) return 'not_running'
  if (current && (!current.url || current.url === 'about:blank')) return 'blank'
  if (current?.image) return 'frame'
  if (current?.withheld) return 'withheld'
  if (snapshot.error && !current) return 'frame_error'
  return 'frame_pending'
}

/**
 * The watch rule: the view may request anything only while it is the
 * selected tab of an open panel (`active`), the page or window is visible,
 * and a session is bound.
 */
export function browserWatching(options: {
  sessionKey: string | null
  active: boolean
  pageVisible: boolean
}): boolean {
  return options.sessionKey !== null && options.active && options.pageVisible
}

/** The install command an `installHint` carries, without its lead-in ("Install with: …"). */
export function installCommandOf(hint: string | undefined): string | null {
  return hint ? hint.replace(/^.*?:\s*/, '') : null
}

export interface BrowserActionError {
  /**
   * What kind of refusal: `blocked` (the browser's address rules), `not_running`
   * (the browser went away), `outdated`, `disabled`, or `failed` (anything else).
   */
  kind: BrowserFailure
  /** The gateway's message. */
  message: string
}

export interface BrowserAddressField {
  /** What the field shows: the draft while the user edits, else the page's address. */
  value: string
  /** The last submit was not an address and was refused without a request. */
  invalid: boolean
  /** Escape has something to undo: a draft or the invalid mark. */
  dirty: boolean
  /** The user typed: keep the draft, clear the invalid mark. */
  change(text: string): void
  /** Escape: drop the draft and the invalid mark. */
  revert(): void
  /** The field lost focus: a draft equal to the page's address is dropped. */
  blur(): void
  /**
   * Enter: navigate to the value. False when it is not an address (`invalid`
   * is set, no request is made); true when the navigation was sent.
   */
  submit(): boolean
}

export interface BrowserView {
  /** The screen to show. */
  phase: BrowserPhase
  /** The watch rule holds: requests and polling may run. Else the view is paused. */
  watching: boolean
  /** The last `browser.status`, when one was read. */
  status: BrowserStatus | undefined
  /** The latest snapshot of a running browser, kept while the next loads; else undefined. */
  snapshot: BrowserSnapshot | undefined
  /** The picture as a `data:` URL (phase `frame`), else null. */
  frameSrc: string | null
  /**
   * When the latest successful snapshot of this session arrived (epoch ms),
   * whether or not its picture differs from the last one; null before the
   * first. What "picture taken at" means: a static page is still re-read.
   */
  snapshotAt: number | null
  /** The page's address when it is http(s): what "open in your own browser" opens. */
  externalUrl: string | null
  /** The command to install the browser engine (phase `not_installed`), when the gateway gave one. */
  installCommand: string | null
  /** The failed status read's message (phase `error`). */
  statusError: string | null
  /**
   * The failed snapshot read's message: phase `frame_error`, or a line over
   * a picture that stays on screen.
   */
  refreshError: string | null
  /** The last failed navigate / history / tab select; cleared when the next one starts. */
  actionError: BrowserActionError | null
  /** The last failed Start's message, shown in the `not_running` state. */
  startError: string | null
  /** A Start is in flight. */
  starting: boolean
  /** A navigate / history / tab select is in flight: the controls are disabled. */
  actionPending: boolean
  /** A snapshot read is in flight. */
  refreshing: boolean
  /** A status read is in flight (the error state's Retry). */
  statusFetching: boolean
  /** The address field's state and rules. */
  address: BrowserAddressField
  /** Start a browser for the session (`browser.start`); the picture follows once it runs. */
  start(): void
  /** Navigate to typed text. False (no request) when it is not an http(s) address, a host or `about:blank`. */
  navigate(text: string): boolean
  /** Back, forward or reload (`browser.history`). */
  history(action: 'back' | 'forward' | 'reload'): void
  /** Bring a tab to the front (`browser.tabs.select`). */
  selectTab(tabId: string): void
  /** Read the picture again now. */
  refresh(): void
  /** Read the status again (the error state's Retry). */
  retryStatus(): void
}

/** The cache key of one session's status or snapshot. */
export function browserViewKey(sessionKey: string | null, part: 'status' | 'snapshot') {
  return ['browser-view', sessionKey, part] as const
}

/** A value that belongs to one session. */
interface Scoped<T> {
  sessionKey: string | null
  value: T
}

/** The mutation key of one session's actions or starts; pending ones are counted by it. */
const mutationKeyOf = (sessionKey: string | null, part: 'act' | 'start') =>
  ['browser-view', part, sessionKey] as const

/**
 * How long a finished action stays in the mutation cache once nothing
 * observes it: the last one's error is what a view of that session shows,
 * also a view mounted again after the user was away.
 */
const ACTION_GC_MS = 30 * 60_000

/**
 * The state of the session's last action (or start), from the mutation
 * cache. Not component state: a request can outlive the view that sent it
 * (the user switches session and back, a console remounts its view per
 * session), and its outcome must still land where it belongs.
 */
function useLastMutation(sessionKey: string | null, part: 'act' | 'start') {
  const states = useMutationState({
    filters: { mutationKey: mutationKeyOf(sessionKey, part), exact: true },
    select: (mutation) => mutation.state as MutationState<unknown, unknown, unknown, unknown>,
  })
  return states.at(-1)
}

/** One action error per failure: the same object for as long as that failure is the last. */
const actionErrors = new WeakMap<object, BrowserActionError>()

function actionErrorOf(error: unknown): BrowserActionError {
  const make = (): BrowserActionError => ({
    kind: browserFailure(error),
    message: errorMessage(error),
  })
  if (typeof error !== 'object' || error === null) return make()
  let known = actionErrors.get(error)
  if (!known) {
    known = make()
    actionErrors.set(error, known)
  }
  return known
}

interface ActionVars {
  sessionKey: string | null
  method: string
  params: Record<string, unknown>
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

const HTTP_URL = /^https?:\/\//i

/**
 * The browser view of one session. `sessionKey: null` is no session bound
 * (phase `no_session`, no request). `active` is true only while the view is
 * the selected tab of an open panel; with the page or window hidden, or
 * `active` false, nothing is requested and nothing polls.
 */
export function useBrowserView({
  sessionKey,
  active,
}: {
  sessionKey: string | null
  active: boolean
}): BrowserView {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const methods = useGatewayMethods()
  const pageVisible = usePageVisible()
  const watching = browserWatching({ sessionKey, active, pageVisible })
  const advertised = !methods || methods.includes(STATUS_METHOD)
  const statusKey = browserViewKey(sessionKey, 'status')
  const snapshotKey = browserViewKey(sessionKey, 'snapshot')

  const status = useQuery<BrowserStatus>({
    queryKey: statusKey,
    queryFn: async () => {
      await rpc.waitForConnection()
      return normalizeStatus(await rpc.call<unknown>(STATUS_METHOD, { sessionKey }))
    },
    enabled: advertised && watching,
    retry: false,
    refetchInterval: (query) =>
      watching && query.state.data && !query.state.data.running ? STATUS_INTERVAL_MS : false,
  })
  const running = status.data?.running === true

  const snapshot = useQuery<BrowserSnapshot>({
    queryKey: snapshotKey,
    queryFn: async ({ queryKey }) => {
      await rpc.waitForConnection()
      const query = queryClient.getQueryCache().find({ queryKey, exact: true })
      try {
        const next = normalizeSnapshot(await rpc.call<unknown>(SNAPSHOT_METHOD, { sessionKey }))
        if (query) snapshotFailures.delete(query)
        return next
      } catch (error) {
        if (query) snapshotFailures.set(query, (snapshotFailures.get(query) ?? 0) + 1)
        throw error
      }
    },
    enabled: advertised && running && watching,
    retry: false,
    // The previous picture stays while the next loads, but never another
    // session's: the key differs only by session, so a plain keepPreviousData
    // would show session A's page under session B until B's first picture.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[1] === sessionKey ? previous : undefined,
    refetchInterval: (query) =>
      watching ? snapshotDelay(snapshotFailures.get(query) ?? 0) : false,
    refetchIntervalInBackground: false,
  })

  // A browser that went away (closed, reaped) reads as stopped again.
  useEffect(() => {
    if (snapshot.data && !snapshot.data.running) {
      void queryClient.invalidateQueries({ queryKey: browserViewKey(sessionKey, 'status') })
    }
  }, [snapshot.data, queryClient, sessionKey])
  // So does a failed picture: the browser may be gone, turned off or no
  // longer installed (a gateway restarted with another config), and only the
  // status says which. The ladder follows the status, not the last picture.
  const snapshotFailedAt = snapshot.isError ? snapshot.errorUpdatedAt : 0
  useEffect(() => {
    if (snapshotFailedAt > 0) {
      void queryClient.invalidateQueries({ queryKey: browserViewKey(sessionKey, 'status') })
    }
  }, [snapshotFailedAt, queryClient, sessionKey])

  const refresh = useCallback(
    () => void queryClient.invalidateQueries({ queryKey: browserViewKey(sessionKey, 'snapshot') }),
    [queryClient, sessionKey],
  )

  // Everything below is the bound session's own: an action, an error or a
  // draft address of one session never shows under another. A request can
  // outlive the binding and the view (the user switches session while it is
  // in flight), so its pending state and its error are read from the mutation
  // cache by session, never kept in this component.
  const act = useMutation({
    mutationKey: mutationKeyOf(sessionKey, 'act'),
    mutationFn: async (vars: ActionVars) =>
      rpc.call<unknown>(vars.method, { sessionKey: vars.sessionKey, ...vars.params }),
    onSuccess: (_data, vars) =>
      void queryClient.invalidateQueries({ queryKey: browserViewKey(vars.sessionKey, 'snapshot') }),
    gcTime: ACTION_GC_MS,
  })
  const startMutation = useMutation({
    mutationKey: mutationKeyOf(sessionKey, 'start'),
    mutationFn: async (key: string | null) =>
      normalizeStatus(await rpc.call<unknown>(START_METHOD, { sessionKey: key })),
    onSuccess: (next, key) => {
      queryClient.setQueryData(browserViewKey(key, 'status'), next)
      void queryClient.invalidateQueries({ queryKey: browserViewKey(key, 'snapshot') })
    },
    gcTime: ACTION_GC_MS,
  })
  const actionPending = useIsMutating({ mutationKey: mutationKeyOf(sessionKey, 'act') }) > 0
  const starting = useIsMutating({ mutationKey: mutationKeyOf(sessionKey, 'start') }) > 0
  // The last one decides: an error is cleared when the next one starts.
  const lastAction = useLastMutation(sessionKey, 'act')
  const actionError = lastAction?.status === 'error' ? actionErrorOf(lastAction.error) : null
  const lastStart = useLastMutation(sessionKey, 'start')
  const startError = lastStart?.status === 'error' ? errorMessage(lastStart.error) : null
  const runAction = (method: string, params: Record<string, unknown>) =>
    act.mutate({ sessionKey, method, params })

  const current = snapshot.data?.running ? snapshot.data : undefined
  const phase = browserPhase({
    sessionKey,
    advertised,
    status: { isPending: status.isPending, error: status.error, data: status.data },
    snapshot: { error: snapshot.error, data: snapshot.data },
  })

  const navigate = (text: string): boolean => {
    const url = normalizeAddress(text)
    if (!url) return false
    runAction(NAVIGATE_METHOD, { url })
    return true
  }

  const [field, setField] = useState<Scoped<{ draft: string | null; invalid: boolean }> | null>(
    null,
  )
  const mine = field?.sessionKey === sessionKey ? field.value : { draft: null, invalid: false }
  const setMine = (value: { draft: string | null; invalid: boolean }) =>
    setField({ sessionKey, value })
  const value = mine.draft ?? current?.url ?? ''
  const address: BrowserAddressField = {
    value,
    invalid: mine.invalid,
    dirty: mine.draft !== null || mine.invalid,
    change(text) {
      setMine({ draft: text, invalid: false })
    },
    revert() {
      setMine({ draft: null, invalid: false })
    },
    blur() {
      if (mine.draft !== null && mine.draft === (current?.url ?? '')) {
        setMine({ draft: null, invalid: mine.invalid })
      }
    },
    submit() {
      if (!navigate(value)) {
        setMine({ draft: mine.draft, invalid: true })
        return false
      }
      setMine({ draft: null, invalid: false })
      return true
    },
  }

  return {
    phase,
    watching,
    status: status.data,
    snapshot: current,
    frameSrc:
      phase === 'frame' && current?.image
        ? `data:${current.image.mime};base64,${current.image.data}`
        : null,
    snapshotAt:
      current && !snapshot.isPlaceholderData && snapshot.dataUpdatedAt > 0
        ? snapshot.dataUpdatedAt
        : null,
    externalUrl: current?.url && HTTP_URL.test(current.url) ? current.url : null,
    installCommand: installCommandOf(status.data?.installHint),
    statusError: status.isError ? errorMessage(status.error) : null,
    refreshError: snapshot.isError ? errorMessage(snapshot.error) : null,
    actionError,
    startError,
    starting,
    actionPending,
    refreshing: snapshot.isFetching,
    statusFetching: status.isFetching,
    address,
    start: () => startMutation.mutate(sessionKey),
    navigate,
    history: (action) => runAction(HISTORY_METHOD, { action }),
    selectTab: (tabId) => runAction(SELECT_TAB_METHOD, { tabId }),
    refresh,
    retryStatus: () => void status.refetch(),
  }
}
