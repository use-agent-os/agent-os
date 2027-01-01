import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  ExternalLink,
  EyeOff,
  Globe,
  Lock,
  MonitorOff,
  PlugZap,
  RotateCw,
  ShieldAlert,
} from 'lucide-react'
import { useRef, useState, type FormEvent } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webPanel'
import { useBrowserView } from '@/lib/use-browser-view'
import { cn } from '@/lib/utils'
import { Button } from '@/web/components/ui/button'
import { SegmentedControl } from '@/web/components/ui/segmented-control'
import { EmptyState, ErrorState, Skeleton } from '@/web/components/ui/states'
import { SimpleTooltip } from '@/web/components/ui/tooltip'
import '@/web/styles/workspace-panel.css'
import type { ToolTabProps } from '../registry'

function ToolbarButton(props: {
  label: string
  onClick(): void
  disabled?: boolean
  spinning?: boolean
  children: React.ReactNode
}) {
  return (
    <SimpleTooltip side="bottom" label={props.label}>
      <button
        type="button"
        aria-label={props.label}
        disabled={props.disabled}
        onClick={props.onClick}
        className={cn('ws-icon-button target', props.spinning && 'ws-spinning')}
      >
        {props.children}
      </button>
    </SimpleTooltip>
  )
}

function State(props: {
  icon: React.ReactNode
  title: string
  body?: React.ReactNode
  action?: React.ReactNode
}) {
  return (
    <div className="ws-state">
      <EmptyState
        size="sm"
        icon={props.icon}
        title={props.title}
        description={props.body}
        action={props.action}
      />
    </div>
  )
}

/**
 * The Browser tab: a live view of the browser the session's agent drives
 * through its browser tool. A page image refreshed every two seconds while
 * the tab is on screen, the browser's tabs, an address bar and
 * back/forward/reload. Clicks and typing on the page stay with the agent.
 */
export function BrowserTab({ sessionKey, active }: ToolTabProps) {
  const view = useBrowserView({ sessionKey, active })
  const { phase, watching, address } = view
  const current = view.snapshot
  const [zoom, setZoom] = useState<'fit' | 'actual'>('fit')
  const input = useRef<HTMLInputElement>(null)

  // The web panel is always bound to a session.
  if (phase === 'no_session') return null
  if (phase === 'outdated') {
    return (
      <State
        icon={<MonitorOff />}
        title={t('webPanel.browserOutdatedTitle')}
        body={t('webPanel.browserOutdatedBody')}
      />
    )
  }
  if (phase === 'loading') {
    return (
      <div className="ws-state" role="status" aria-label={t('webPanel.browserLoading')}>
        <Skeleton className="h-40 w-full max-w-md rounded-2xl" />
      </div>
    )
  }
  if (phase === 'error') {
    return (
      <div className="p-3">
        <ErrorState
          message={view.statusError}
          onRetry={view.retryStatus}
          retrying={view.statusFetching}
        />
      </div>
    )
  }
  if (phase === 'disabled') {
    return (
      <State
        icon={<PlugZap />}
        title={t('webPanel.browserDisabledTitle')}
        body={t('webPanel.browserDisabledBody')}
      />
    )
  }
  if (phase === 'not_installed') {
    return (
      <State
        icon={<AlertTriangle />}
        title={t('webPanel.browserNotInstalledTitle')}
        body={
          <>
            {t('webPanel.browserNotInstalledBody')}
            {view.installCommand !== null ? (
              <code className="well ws-code-hint">{view.installCommand}</code>
            ) : null}
          </>
        }
      />
    )
  }
  if (phase === 'attach_unconfirmed') {
    return (
      <State
        icon={<ShieldAlert />}
        title={t('webPanel.browserAttachTitle')}
        body={t('webPanel.browserAttachBody')}
      />
    )
  }
  if (phase === 'not_running') {
    return (
      <State
        icon={<Globe />}
        title={t('webPanel.browserNotRunningTitle')}
        body={
          <>
            {t('webPanel.browserNotRunningBody')}
            {view.startError !== null ? (
              <span role="alert" className="mt-2 block text-danger">
                {t('webPanel.browserStartFailed', { message: view.startError })}
              </span>
            ) : null}
          </>
        }
        action={
          view.status?.canStart ? (
            <Button
              variant="primary"
              size="sm"
              onClick={view.start}
              disabled={view.starting}
              aria-busy={view.starting || undefined}
            >
              {view.starting ? t('webPanel.browserStarting') : t('webPanel.browserStart')}
            </Button>
          ) : null
        }
      />
    )
  }

  const busy = view.actionPending || view.refreshing
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!address.submit()) return
    input.current?.blur()
  }
  const external = view.externalUrl
  const tabs = current?.tabs ?? []
  const stageId = `ws-browser-stage-${(sessionKey ?? '').replace(/[^A-Za-z0-9_-]/g, '_')}`
  const refreshError = view.refreshError
  const addressError = address.invalid ? t('webPanel.browserInvalidAddress') : null
  const showsFrame = phase === 'frame'

  let stage: React.ReactNode
  if (phase === 'blank') {
    // A blank tab's frame is a white rectangle: say what it is instead.
    stage = (
      <State
        icon={<Globe />}
        title={t('webPanel.browserBlankTitle')}
        body={t('webPanel.browserBlankBody')}
      />
    )
  } else if (phase === 'frame') {
    stage = (
      <img
        src={view.frameSrc ?? undefined}
        alt={
          current?.title
            ? t('webPanel.browserPage', { title: current.title })
            : t('webPanel.browserPageUntitled')
        }
        className="ws-browser-image"
        // Inline: the base stylesheet caps every image at its box.
        style={
          zoom === 'actual'
            ? { width: 'auto', maxWidth: 'none', alignSelf: 'flex-start', flexShrink: 0 }
            : undefined
        }
        draggable={false}
      />
    )
  } else if (phase === 'withheld') {
    stage = (
      <State
        icon={<EyeOff />}
        title={t('webPanel.browserWithheldTitle')}
        body={t('webPanel.browserWithheldBody')}
      />
    )
  } else if (phase === 'frame_error') {
    stage = (
      <div className="p-3">
        <ErrorState message={refreshError} onRetry={view.refresh} retrying={view.refreshing} />
      </div>
    )
  } else {
    stage = (
      <div className="ws-browser-skeleton" role="status" aria-label={t('webPanel.browserLoading')}>
        <Skeleton className="h-full w-full rounded-xl" />
      </div>
    )
  }

  return (
    <div className="ws-browser">
      <form className="ws-toolbar ws-browser-bar" onSubmit={submit}>
        <ToolbarButton
          label={t('webPanel.browserBack')}
          onClick={() => view.history('back')}
          disabled={view.actionPending}
        >
          <ArrowLeft />
        </ToolbarButton>
        <ToolbarButton
          label={t('webPanel.browserForward')}
          onClick={() => view.history('forward')}
          disabled={view.actionPending}
        >
          <ArrowRight />
        </ToolbarButton>
        <ToolbarButton
          label={t('webPanel.browserReload')}
          onClick={() => view.history('reload')}
          disabled={view.actionPending}
          spinning={busy}
        >
          <RotateCw />
        </ToolbarButton>
        <div className="ws-field-wrap">
          {external?.startsWith('https:') ? <Lock aria-hidden /> : <Globe aria-hidden />}
          <input
            ref={input}
            type="text"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
            value={address.value}
            onChange={(e) => address.change(e.target.value)}
            onFocus={(e) => e.currentTarget.select()}
            onBlur={address.blur}
            onKeyDown={(e) => {
              if (e.key === 'Escape' && address.dirty) {
                e.preventDefault()
                address.revert()
              }
            }}
            aria-label={t('webPanel.browserAddress')}
            aria-invalid={addressError ? true : undefined}
            aria-describedby={addressError ? `${stageId}-address-error` : undefined}
            placeholder={t('webPanel.browserAddressPlaceholder')}
            className="ws-field ws-address"
          />
        </div>
        {external ? (
          <SimpleTooltip side="bottom" label={t('webPanel.browserOpenExternal')}>
            <a
              href={external}
              target="_blank"
              rel="noopener noreferrer"
              aria-label={t('webPanel.browserOpenExternal')}
              className="ws-icon-button target"
            >
              <ExternalLink />
            </a>
          </SimpleTooltip>
        ) : null}
      </form>
      {addressError ? (
        <p id={`${stageId}-address-error`} role="alert" className="ws-note" data-tone="danger">
          <AlertTriangle aria-hidden />
          {addressError}
        </p>
      ) : null}
      {tabs.length > 1 ? (
        <div role="tablist" aria-label={t('webPanel.browserTabs')} className="ws-btabs">
          {tabs.map((tab) => (
            <button
              key={tab.tabId}
              type="button"
              role="tab"
              aria-selected={tab.tabId === current?.activeTabId}
              aria-controls={stageId}
              tabIndex={tab.tabId === current?.activeTabId ? 0 : -1}
              title={tab.url}
              onClick={() => view.selectTab(tab.tabId)}
              onKeyDown={(e) => {
                const index = tabs.indexOf(tab)
                const next =
                  e.key === 'ArrowRight' ? index + 1 : e.key === 'ArrowLeft' ? index - 1 : null
                if (next === null) return
                e.preventDefault()
                const to = tabs[(next + tabs.length) % tabs.length]
                const sibling = e.currentTarget.parentElement?.querySelector<HTMLElement>(
                  `[data-tab-id="${to?.tabId}"]`,
                )
                sibling?.focus()
              }}
              data-tab-id={tab.tabId}
              className="ws-btab target"
            >
              <Globe aria-hidden />
              <span className="truncate">{tab.title || tab.url || tab.tabId}</span>
            </button>
          ))}
        </div>
      ) : null}
      {current?.truncated ? (
        <p className="ws-note" data-tone="info">
          {t('webPanel.browserMoreTabs')}
        </p>
      ) : null}
      {view.actionError ? (
        <p role="alert" className="ws-note" data-tone="danger">
          <AlertTriangle aria-hidden />
          {t('webPanel.browserActionFailed', { message: view.actionError.message })}
        </p>
      ) : refreshError && current ? (
        <p role="alert" className="ws-note" data-tone="danger">
          <AlertTriangle aria-hidden />
          {t('webPanel.browserRefreshFailed', { message: refreshError })}
        </p>
      ) : null}
      <div
        id={stageId}
        role="region"
        aria-label={t('webPanel.toolBrowser')}
        tabIndex={showsFrame ? 0 : undefined}
        className="well ws-browser-stage"
        data-hug={(showsFrame && zoom === 'fit') || undefined}
      >
        {stage}
      </div>
      <div className="ws-browser-foot">
        {/* One paragraph that wraps on a narrow panel: never cut short. */}
        <p className="ws-browser-status">
          <span className="ws-live-dot" data-live={watching || undefined} aria-hidden />
          {watching ? t('webPanel.browserLive') : t('webPanel.browserPaused')}
          <span aria-hidden> · </span>
          {t('webPanel.browserReadOnly')}
        </p>
        {showsFrame ? (
          <SegmentedControl
            size="sm"
            kind="toggle"
            aria-label={t('webPanel.browserZoom')}
            value={zoom}
            onChange={setZoom}
            options={[
              { value: 'fit', label: t('webPanel.browserZoomFit') },
              { value: 'actual', label: t('webPanel.browserZoomActual') },
            ]}
          />
        ) : null}
      </div>
    </div>
  )
}
