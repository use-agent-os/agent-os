import './browser.css'
import {
  AppWindow,
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  CircleArrowUp,
  Eye,
  EyeOff,
  Globe,
  ImageOff,
  LoaderCircle,
  MessagesSquare,
  Package,
  PowerOff,
  RotateCw,
  ShieldAlert,
  SquareDashed,
  TriangleAlert,
} from 'lucide-react'
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from 'react'
import type { BrowserSnapshot } from '@/lib/browser-view'
import { BROWSER_TOOL_METHODS, toolAvailable, useGatewayMethods } from '@/lib/gateway-methods'
import {
  useBrowserView,
  type BrowserActionError,
  type BrowserView as BrowserViewState,
} from '@/lib/use-browser-view'
import { Button } from '~/components/ui/button'
import { t, type MessageKey } from '~/i18n'
import { desktopApi } from '~/lib/desktop-api'
import { useUi } from '~/stores/ui'
import type { SettingsSection } from '~/views/settings/sections'
import { OfflineScreen, useWorkspaceOffline } from '../workspace/offline'
import { Banner, IconButton, Seg, StateScreen, Wait, type BannerProps } from '../workspace/parts'
import {
  clockTime,
  fill,
  liveState,
  revealSelected,
  richParts,
  rovingTarget,
  watchFade,
} from './logic'

export interface BrowserViewProps {
  /** The session whose browser is shown; null where no conversation is open. */
  sessionKey: string | null
  /** The Browser tab is the selected tab of an open panel. */
  active: boolean
}

const BROWSER_TOOL = { methods: BROWSER_TOOL_METHODS }

/**
 * The workspace panel's Browser tab: a picture of the bound session's
 * browser, refreshed while someone is looking, with its tabs, an address
 * field and back / forward / reload. View only: clicks and typing on the
 * page stay with the agent. Renders `.bv` as the only child of its pane.
 */
export function BrowserView({ sessionKey, active }: BrowserViewProps) {
  const methods = useGatewayMethods()
  const offline = useWorkspaceOffline()
  // As Files: an unreachable gateway is the whole tab, not a stale picture
  // still marked live. The session's picture comes back with the gateway.
  if (offline) {
    return (
      <div className="bv">
        <OfflineScreen reason={offline} />
      </div>
    )
  }
  if (sessionKey === null) {
    return (
      <div className="bv">
        <StateScreen
          icon={MessagesSquare}
          title={t('browser.noSession.title')}
          body={t('browser.noSession.body')}
        />
      </div>
    )
  }
  // A gateway that lists its methods without the browser's: nothing is
  // mounted that could call it. With no list, the hook finds out itself.
  if (!toolAvailable(BROWSER_TOOL, methods)) {
    return (
      <div className="bv">
        <OutdatedScreen />
      </div>
    )
  }
  // One mount per session: the picture on screen, its time, the zoom and a
  // dismissed banner belong to the session they were seen in.
  return <SessionBrowser key={sessionKey} sessionKey={sessionKey} active={active} />
}

/** "Open Settings" on the section that holds the next step. */
function OpenSettings({ section }: { section: SettingsSection }) {
  const openSettings = useUi((s) => s.openSettings)
  return <Button onClick={() => openSettings(section)}>{t('workspace.openSettings')}</Button>
}

function OutdatedScreen() {
  return (
    <StateScreen
      icon={CircleArrowUp}
      title={t('browser.outdated.title')}
      body={t('browser.outdated.body')}
      actions={<OpenSettings section="about" />}
    />
  )
}

/** A catalog string with its `<code>` spans drawn as inline code. */
function rich(key: MessageKey): ReactNode {
  return richParts(t(key)).map((part, index) =>
    part.code ? <code key={index}>{part.text}</code> : part.text,
  )
}

function SessionBrowser({ sessionKey, active }: { sessionKey: string; active: boolean }) {
  const view = useBrowserView({ sessionKey, active })
  const root = useRef<HTMLDivElement>(null)
  useKeptFocus(root)
  let content: ReactNode
  switch (view.phase) {
    case 'blank':
    case 'frame':
    case 'withheld':
    case 'frame_error':
    case 'frame_pending':
      content = <RunningBrowser view={view} />
      break
    default:
      content = beforeRunning(view)
  }
  // One root for every phase, so the focus keeper sees a control that goes
  // away (Start, replaced by the page) from the element that held it.
  return (
    <div className="bv" ref={root}>
      {content}
    </div>
  )
}

/**
 * Where focus goes when the control that held it leaves the tab (Start,
 * replaced by the page; a dismissed banner; a tab the agent closed): the
 * stage when it is a stop, else the selected tab, else the address field,
 * else the first control there is.
 */
export function focusNeighbor(root: HTMLElement): HTMLElement | null {
  const stage = root.querySelector<HTMLElement>('.bv-stage[tabindex="0"]')
  // The selected tab itself, not whichever tab holds the strip's stop.
  const tab = root.querySelector<HTMLElement>('.bv-tab[aria-selected="true"]')
  const address = root.querySelector<HTMLElement>('.bv-address input')
  const first = root.querySelector<HTMLElement>(
    'button:not([disabled]), input:not([disabled]), [tabindex="0"]',
  )
  return stage ?? tab ?? address ?? first
}

/**
 * Keep focus inside the tab when the element that had it is removed: the
 * browser would leave it on the page's body. Focus the user moved elsewhere
 * on purpose (another control, outside the tab) is left alone.
 */
function useKeptFocus(root: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const el = root.current
    if (!el) return
    let last: HTMLElement | null = null
    const onIn = (event: FocusEvent) => {
      last = event.target instanceof HTMLElement ? event.target : null
    }
    // Focus that went to another element outside the tab is not ours to keep.
    // A removal moves it nowhere (no related target), so the last one stays.
    const onOut = (event: FocusEvent) => {
      const next = event.relatedTarget
      if (next instanceof Node && !el.contains(next)) last = null
    }
    // Any change below the root, whichever component made it: checked once
    // the change is in, before the frame is painted.
    const watch =
      typeof MutationObserver === 'undefined'
        ? null
        : new MutationObserver(() => {
            if (!last || last.isConnected) return
            const active = document.activeElement
            if (active && active !== document.body && active !== document.documentElement) return
            last = null
            const next = focusNeighbor(el)
            next?.focus({ preventScroll: true })
            // A tab that takes focus must be seen: the strip may be scrolled
            // away from the selected one. Only the strip moves.
            const strip = next?.closest<HTMLElement>('.bv-tabs__list')
            if (strip) revealSelected(strip)
          })
    watch?.observe(el, { childList: true, subtree: true })
    el.addEventListener('focusin', onIn)
    el.addEventListener('focusout', onOut)
    return () => {
      watch?.disconnect()
      el.removeEventListener('focusin', onIn)
      el.removeEventListener('focusout', onOut)
    }
  }, [root])
}

/** The whole tab while no browser runs: one state screen with the next step. */
function beforeRunning(view: BrowserViewState): ReactNode {
  switch (view.phase) {
    case 'no_session':
      return (
        <StateScreen
          icon={MessagesSquare}
          title={t('browser.noSession.title')}
          body={t('browser.noSession.body')}
        />
      )
    case 'outdated':
      return <OutdatedScreen />
    case 'loading':
      return <Wait label={t('browser.loading')} />
    case 'error':
      return (
        <StateScreen
          icon={TriangleAlert}
          tone="danger"
          title={t('browser.statusFailed.title')}
          body={t('browser.statusFailed.body')}
          detail={view.statusError ?? undefined}
          actions={
            <Button
              aria-disabled={view.statusFetching || undefined}
              onClick={view.statusFetching ? undefined : view.retryStatus}
            >
              {t('files.retry')}
            </Button>
          }
        />
      )
    case 'disabled':
      return (
        <StateScreen
          icon={PowerOff}
          title={t('browser.disabled.title')}
          body={rich('browser.disabled.body')}
          actions={<OpenSettings section="advanced" />}
        />
      )
    case 'not_installed':
      return (
        <StateScreen
          icon={Package}
          tone="warn"
          title={t('browser.notInstalled.title')}
          body={t('browser.notInstalled.body')}
          command={view.installCommand ?? undefined}
        />
      )
    case 'attach_unconfirmed':
      return (
        <StateScreen
          icon={ShieldAlert}
          tone="warn"
          title={t('browser.attach.title')}
          body={rich('browser.attach.body')}
          actions={<OpenSettings section="advanced" />}
        />
      )
    default: {
      const canStart = view.status?.canStart === true
      return (
        <StateScreen
          icon={AppWindow}
          title={t('browser.notRunning.title')}
          body={canStart ? t('browser.notRunning.body') : t('browser.notRunning.bodyNoStart')}
          actions={
            canStart ? (
              <Button
                variant="primary"
                // Busy, not disabled: the button keeps the focus it has.
                aria-disabled={view.starting || undefined}
                onClick={view.starting ? undefined : view.start}
              >
                {view.starting ? t('browser.starting') : t('browser.start')}
              </Button>
            ) : undefined
          }
          error={
            view.startError !== null
              ? fill(t('browser.startFailed'), { message: view.startError })
              : undefined
          }
        />
      )
    }
  }
}

/** The picture on screen: swapped in only once the next one is decoded. */
interface Shown {
  src: string
  width: number
  height: number
}

/**
 * Hold the picture on screen until the next one is decoded off screen, so a
 * refresh never flashes blank. A read that returns the same bytes changes
 * nothing here; when the picture was taken is the hook's `snapshotAt`.
 */
function useShownPicture(src: string | null): Shown | null {
  const [shown, setShown] = useState<Shown | null>(null)
  const shownSrc = shown?.src ?? null
  useEffect(() => {
    if (src === null || src === shownSrc) return
    let live = true
    const next = new Image()
    next.src = src
    // An environment without decode() swaps at once; a picture that does
    // not decode is swapped too, so the view never sticks on an old one.
    const decoded = typeof next.decode === 'function' ? next.decode() : Promise.resolve()
    void decoded
      .catch(() => undefined)
      .then(() => {
        if (!live) return
        setShown({ src, width: next.naturalWidth, height: next.naturalHeight })
      })
    return () => {
      live = false
    }
  }, [src, shownSrc])
  return shown
}

type Zoom = 'fit' | 'actual'

/**
 * Action errors the user dismissed. The hook hands out one object per
 * failure, also to a view mounted again (the session left and came back),
 * so a dismissed banner stays dismissed across the round trip.
 */
const dismissedErrors = new WeakSet<BrowserActionError>()

function actionBanner(error: BrowserActionError): Omit<BannerProps, 'onDismiss'> {
  switch (error.kind) {
    case 'blocked':
      return {
        tone: 'warn',
        text: t('browser.action.blocked'),
        rest: t('browser.action.blocked.rest'),
      }
    case 'not_running':
      return { tone: 'danger', text: t('browser.action.notRunning') }
    case 'outdated':
      return {
        tone: 'warn',
        text: t('browser.action.outdated'),
        rest: t('browser.action.outdated.rest'),
      }
    case 'disabled':
      return { tone: 'warn', text: t('browser.action.disabled') }
    default:
      return { tone: 'danger', text: fill(t('browser.action.failed'), { message: error.message }) }
  }
}

/** A running browser: toolbar, tab strip, banners, the stage and the footer. */
function RunningBrowser({ view }: { view: BrowserViewState }) {
  const { phase, address, actionPending, snapshot } = view
  const ids = useId()
  const errorId = `${ids}-address-error`
  const stageId = `${ids}-stage`
  const [zoom, setZoom] = useState<Zoom>('fit')
  const [, setDismissed] = useState<BrowserActionError | null>(null)
  const shown = useShownPicture(view.frameSrc)
  const picture = phase === 'frame' ? shown : null
  // The time of the latest read once its picture is the one on screen (a
  // new one may still be decoding behind the old one).
  const [pictureAt, setPictureAt] = useState<{ src: string; at: number } | null>(null)
  if (
    view.frameSrc !== null &&
    view.snapshotAt !== null &&
    picture?.src === view.frameSrc &&
    pictureAt?.at !== view.snapshotAt
  ) {
    setPictureAt({ src: view.frameSrc, at: view.snapshotAt })
  }
  const time =
    picture && pictureAt && pictureAt.src === picture.src ? clockTime(new Date(pictureAt.at)) : null
  const live = liveState(view.watching, view.refreshError)
  const actionError =
    view.actionError && !dismissedErrors.has(view.actionError) ? view.actionError : null
  const dismiss = (error: BrowserActionError) => {
    dismissedErrors.add(error)
    setDismissed(error)
  }
  const scrollable = picture !== null && zoom === 'actual'

  const external = view.externalUrl
  const openOutside = () => {
    if (external) void desktopApi().app.openExternal(external)
  }

  let stage: ReactNode
  let stageState = false
  if (phase === 'blank') {
    stageState = true
    stage = (
      <StateScreen
        icon={SquareDashed}
        title={t('browser.blank.title')}
        body={t('browser.blank.body')}
      />
    )
  } else if (phase === 'withheld') {
    stageState = true
    stage = (
      <StateScreen
        icon={EyeOff}
        title={t('browser.withheld.title')}
        body={t('browser.withheld.body')}
      />
    )
  } else if (phase === 'frame_error') {
    stageState = true
    stage = (
      <StateScreen
        icon={ImageOff}
        tone="danger"
        title={t('browser.frameError.title')}
        body={t('browser.frameError.body')}
        detail={view.refreshError ?? undefined}
        actions={<Button onClick={view.refresh}>{t('files.retry')}</Button>}
      />
    )
  } else if (picture) {
    const title = snapshot?.title ?? ''
    stage = (
      <figure className="bv-figure">
        <div className="bv-shot">
          <img
            src={picture.src}
            alt={title ? fill(t('browser.frame.alt'), { title }) : t('browser.frame.altUntitled')}
            draggable={false}
          />
        </div>
        <figcaption className="bv-caption">
          <span className="bv-caption__title" title={title || undefined}>
            {title || t('browser.tab.untitled')}
          </span>
          {picture.width > 0 && picture.height > 0 ? (
            <span className="bv-caption__size" title={t('browser.frame.size')}>
              {picture.width} × {picture.height}
            </span>
          ) : null}
        </figcaption>
      </figure>
    )
  } else {
    // The first picture is on its way (or still decoding).
    stage = (
      <div className="bv-shot" data-pending="true">
        <div className="bv-shot__wait">
          <Wait label={t('browser.pending')} />
        </div>
      </div>
    )
  }

  return (
    <>
      <div className="bv-top">
        <div className="bv-bar" role="toolbar" aria-label={t('browser.controls')}>
          <div className="bv-bar__nav">
            <IconButton
              icon={ArrowLeft}
              label={t('browser.back')}
              busy={actionPending}
              onClick={() => view.history('back')}
            />
            <IconButton
              icon={ArrowRight}
              label={t('browser.forward')}
              busy={actionPending}
              onClick={() => view.history('forward')}
            />
            <IconButton
              icon={RotateCw}
              label={t('browser.reload')}
              busy={actionPending}
              onClick={() => view.history('reload')}
            />
          </div>
          <div className="bv-address" data-pending={actionPending ? 'true' : undefined}>
            {actionPending ? (
              <LoaderCircle className="bv-address__glyph" size={12} strokeWidth={2} aria-hidden />
            ) : (
              <Globe className="bv-address__glyph" size={12} strokeWidth={2} aria-hidden />
            )}
            <input
              className="mac-input"
              data-mono="true"
              type="text"
              inputMode="url"
              autoComplete="off"
              spellCheck={false}
              aria-label={t('browser.address')}
              placeholder={t('browser.address.placeholder')}
              value={address.value}
              // Read-only, not disabled, while an action is in flight: the
              // field keeps the focus Enter left in it.
              readOnly={actionPending}
              aria-disabled={actionPending || undefined}
              data-invalid={address.invalid ? 'true' : undefined}
              aria-invalid={address.invalid || undefined}
              aria-describedby={address.invalid ? errorId : undefined}
              onChange={(event) => address.change(event.target.value)}
              onFocus={(event) => event.currentTarget.select()}
              onBlur={address.blur}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  if (!actionPending) address.submit()
                } else if (event.key === 'Escape' && address.dirty) {
                  // Revert the draft; a sheet closes only on a clean field.
                  event.preventDefault()
                  event.stopPropagation()
                  address.revert()
                }
              }}
            />
          </div>
          <IconButton
            icon={ArrowUpRight}
            label={t('browser.openExternal')}
            disabled={external === null}
            onClick={openOutside}
          />
        </div>
        {address.invalid ? (
          <p className="bv-bar__error" id={errorId} role="alert">
            {t('browser.address.invalid')}
          </p>
        ) : null}
      </div>
      {snapshot && snapshot.tabs.length > 1 ? (
        <TabStrip
          snapshot={snapshot}
          pending={actionPending}
          stageId={stageId}
          onSelect={view.selectTab}
        />
      ) : null}
      {phase === 'frame' && view.refreshError !== null ? (
        <Banner
          tone="warn"
          text={t('browser.refreshFailed')}
          rest={time ? fill(t('browser.refreshFailed.since'), { time }) : undefined}
          action={{ label: t('files.retry'), onClick: view.refresh }}
        />
      ) : null}
      {actionError ? (
        <Banner {...actionBanner(actionError)} onDismiss={() => dismiss(actionError)} />
      ) : null}
      <div
        className="bv-stage"
        id={stageId}
        data-zoom={zoom}
        data-state={stageState ? 'true' : undefined}
        aria-busy={picture === null && !stageState ? true : undefined}
        role={scrollable ? 'region' : undefined}
        aria-label={scrollable ? t('browser.stage') : undefined}
        tabIndex={scrollable ? 0 : undefined}
      >
        {stage}
      </div>
      <footer className="bv-foot">
        <span
          className="bv-live"
          data-state={live}
          title={
            live === 'stalled'
              ? t('browser.stalled.title')
              : live === 'paused'
                ? t('browser.paused.title')
                : undefined
          }
        >
          <span className="bv-live__word" role="status">
            <span className="mac-light" aria-hidden="true" />
            {live === 'stalled'
              ? t('browser.stalled')
              : live === 'paused'
                ? t('browser.paused')
                : t('browser.live')}
          </span>
          {time ? (
            <span className="bv-live__time" title={fill(t('browser.frame.time'), { time })}>
              {time}
            </span>
          ) : null}
        </span>
        <span className="bv-viewonly" title={t('browser.viewOnly.long')}>
          <Eye size={12} strokeWidth={2} aria-hidden />
          <span className="bv-viewonly__short">{t('browser.viewOnly.short')}</span>
          <span className="bv-viewonly__long">{t('browser.viewOnly.long')}</span>
        </span>
        {picture ? (
          <Seg
            label={t('browser.zoom')}
            size="sm"
            value={zoom}
            onChange={setZoom}
            options={[
              { value: 'fit', label: t('browser.zoom.fit') },
              { value: 'actual', label: t('browser.zoom.actual') },
            ]}
          />
        ) : null}
      </footer>
    </>
  )
}

/**
 * The agent's tabs, from two up. One tab stop: arrow keys, Home and End move
 * focus; Enter or Space selects (selecting calls the gateway, so it does not
 * follow focus). The stop is the focused tab while focus is in the strip;
 * once focus leaves, it is the selected tab again, so a selection the agent
 * changed meanwhile is where Tab lands.
 */
function TabStrip({
  snapshot,
  pending,
  stageId,
  onSelect,
}: {
  snapshot: BrowserSnapshot
  pending: boolean
  stageId: string
  onSelect: (tabId: string) => void
}) {
  const tabs = snapshot.tabs
  const activeId = snapshot.activeTabId ?? tabs.find((tab) => tab.active)?.tabId ?? null
  const [focusId, setFocusId] = useState<string | null>(null)
  const stopId = tabs.some((tab) => tab.tabId === focusId)
    ? focusId
    : (activeId ?? tabs[0]?.tabId ?? null)
  const list = useRef<HTMLDivElement>(null)
  const buttons = useRef<(HTMLButtonElement | null)[]>([])
  // What the strip holds, titles included: a title that arrives late widens its tab.
  const shape = JSON.stringify([activeId, tabs.map((tab) => [tab.tabId, tab.title])])

  // Fade the side that hides tabs, following the content as well as scrolls.
  useEffect(() => {
    const el = list.current
    return el ? watchFade(el) : undefined
  }, [])
  // The selected tab is in view whenever the selection or the list changes,
  useLayoutEffect(() => {
    if (list.current) revealSelected(list.current)
  }, [shape])
  // and whenever the strip's own size does (docked from a wide sheet into
  // the side panel, the panel or the window resized).
  useEffect(() => {
    const el = list.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const sized = new ResizeObserver(() => revealSelected(el))
    sized.observe(el)
    return () => sized.disconnect()
  }, [])

  return (
    <div className="bv-tabs">
      <div
        className="bv-tabs__list"
        role="tablist"
        aria-label={t('browser.tabs')}
        ref={list}
        onBlur={(event) => {
          const next = event.relatedTarget
          if (!(next instanceof Node && event.currentTarget.contains(next))) setFocusId(null)
        }}
      >
        {tabs.map((tab, index) => {
          const selected = tab.tabId === activeId
          const title = tab.title || t('browser.tab.untitled')
          return (
            <button
              key={tab.tabId}
              ref={(el) => {
                buttons.current[index] = el
              }}
              type="button"
              role="tab"
              className="bv-tab"
              aria-selected={selected}
              aria-controls={stageId}
              tabIndex={tab.tabId === stopId ? 0 : -1}
              title={title}
              // Busy, not disabled: the tab keeps the focus it has.
              aria-disabled={pending || undefined}
              onFocus={() => setFocusId(tab.tabId)}
              onClick={() => {
                setFocusId(tab.tabId)
                if (!selected && !pending) onSelect(tab.tabId)
              }}
              onKeyDown={(event) => {
                const next = rovingTarget(event.key, index, tabs.length)
                if (next === null) return
                event.preventDefault()
                const target = tabs[next]
                if (!target) return
                setFocusId(target.tabId)
                buttons.current[next]?.focus()
              }}
            >
              <span>{title}</span>
            </button>
          )
        })}
      </div>
      {snapshot.truncated ? (
        <span className="bv-tabs__more" title={t('browser.tabs.more.title')}>
          {t('browser.tabs.more')}
        </span>
      ) : null}
    </div>
  )
}
