import {
  Copy,
  Eye,
  EyeOff,
  ExternalLink,
  Globe,
  Laptop,
  Play,
  RotateCw,
  Server,
  Square,
} from 'lucide-react'
import { useId, useRef, useState } from 'react'
import { toast } from 'sonner'
import type { GatewayState } from '@shared/gateway'
import { DEFAULT_GATEWAY_SETTINGS, gatewayUrl, type GatewaySettings } from '@shared/settings'
import { Button } from '~/components/ui/button'
import { t, type MessageKey } from '~/i18n'
import { desktopApi, isDesktop } from '~/lib/desktop-api'
import { useGateway } from '~/stores/gateway'
import { useSettings } from '~/stores/settings'
import {
  draftFromGateway,
  gatewayDirty,
  gatewayDraftErrors,
  gatewayFromDraft,
  gatewayNeedsRestart,
  switchGatewayMode,
  type GatewayDraft,
} from '../logic'
import { useDraft, useDraftStore } from '../memory/drafts'
import { Card, Choices, Disclosure, Head, Notice, Row, Segmented, Value, type Tone } from '../parts'
import { PairThisDeviceCard } from './DevicePairing'
import { keepFocus, sheetOf, useArrivalFocus } from './focus'

function fill(key: MessageKey, vars: Record<string, string | number>): string {
  return Object.entries(vars).reduce(
    (text, [name, value]) => text.replace(`{${name}}`, String(value)),
    t(key),
  )
}

const TONE: Record<GatewayState, Tone | undefined> = {
  stopped: undefined,
  starting: 'warn',
  running: 'ok',
  stopping: 'warn',
  error: 'danger',
}

/**
 * Settings › Gateway: the state first (running or not, where, what to do
 * about it), then how the app reaches it. Most people run the managed
 * gateway on its defaults and never touch the address, so in that case the
 * address fields fold away under one line.
 */
export function GatewayPane() {
  useArrivalFocus('gateway')
  const saved = useSettings((s) => s.settings.gateway)
  const loaded = useSettings((s) => s.loaded)
  const update = useSettings((s) => s.update)
  const { status, busy, start, stop, restart } = useGateway()

  const needsRestart = gatewayNeedsRestart(saved, status)
  const running = status.state === 'running' || status.state === 'starting'
  const pulsing = status.state === 'starting' || status.state === 'stopping'
  // An external gateway is not the app's to start or stop: the pane shows
  // its state, and the one action left is reconnecting to a changed endpoint.
  const external = saved.mode === 'external'
  const endpoint = status.url ?? gatewayUrl(saved)

  function copyUrl() {
    if (!status.url) return
    void navigator.clipboard?.writeText(status.url)
    toast.success(t('settings.copied'), { id: 'stg-copy' })
  }

  const process =
    status.state !== 'running'
      ? external
        ? t('settings.gateway.pid.external')
        : t('settings.gateway.process.stopped')
      : status.pid !== null
        ? fill('settings.gateway.process.managed', { pid: status.pid })
        : external
          ? t('settings.gateway.pid.external')
          : t('settings.gateway.pid.adopted')

  return (
    <>
      <Head title={t('settings.section.gateway')} blurb={t('settings.section.gateway.blurb')} />

      <Card>
        <div className="gw-hero" aria-label={t('settings.gateway.status')} role="group">
          <span className="gw-hero__mark" data-tone={TONE[status.state]} aria-hidden>
            <Server strokeWidth={1.75} />
          </span>
          <div className="gw-hero__text">
            <div
              className="gw-hero__title"
              data-tone={TONE[status.state]}
              data-pulse={pulsing ? 'true' : undefined}
            >
              {t(`gateway.state.${status.state}`)}
            </div>
            <div className="gw-hero__endpoint">
              <Value title={endpoint}>{endpoint}</Value>
              <Button
                variant="ghost"
                size="icon"
                disabled={!status.url}
                aria-label={t('settings.copy')}
                title={t('settings.copy')}
                onClick={copyUrl}
              >
                <Copy className="size-3.5 text-muted-foreground" strokeWidth={1.75} aria-hidden />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                disabled={status.state !== 'running' || !status.url}
                aria-label={t('settings.gateway.openConsole')}
                title={t('settings.gateway.openConsole')}
                onClick={() => status.url && void desktopApi().app.openExternal(status.url)}
              >
                <ExternalLink
                  className="size-3.5 text-muted-foreground"
                  strokeWidth={1.75}
                  aria-hidden
                />
              </Button>
            </div>
            <div className="gw-hero__process">{process}</div>
          </div>
          {external ? (
            // Reaching the endpoint again needs no setting to change: an
            // external gateway that was down when the app looked, or a probe
            // that failed, is retried here instead of by restarting the app.
            <div className="gw-hero__actions">
              <Button
                disabled={busy || status.state === 'starting' || !isDesktop()}
                onClick={() => void restart()}
              >
                <RotateCw className="size-3.5" strokeWidth={2} aria-hidden />
                {t('settings.gateway.reconnectNow')}
              </Button>
            </div>
          ) : (
            <div className="gw-hero__actions">
              {running ? (
                <>
                  <Button disabled={busy} onClick={() => void stop()}>
                    <Square className="size-3" strokeWidth={2.25} aria-hidden />
                    {t('settings.gateway.stop')}
                  </Button>
                  <Button disabled={busy} onClick={() => void restart()}>
                    <RotateCw className="size-3.5" strokeWidth={2} aria-hidden />
                    {t('settings.gateway.restart')}
                  </Button>
                </>
              ) : (
                <Button
                  variant="primary"
                  disabled={busy || !isDesktop()}
                  onClick={() => void start()}
                >
                  <Play className="size-3.5" strokeWidth={2} aria-hidden />
                  {t('settings.gateway.start')}
                </Button>
              )}
            </div>
          )}
        </div>
        {status.error ? (
          <div className="gw-hero__notice">
            <Notice tone="danger">
              <span className="stg-value" style={{ whiteSpace: 'pre-wrap' }}>
                {status.error}
              </span>
            </Notice>
          </div>
        ) : needsRestart ? (
          <div className="gw-hero__notice">
            <Notice
              action={
                <Button disabled={busy} onClick={() => void restart()}>
                  {external ? t('settings.gateway.reconnectNow') : t('settings.gateway.restartNow')}
                </Button>
              }
            >
              {external
                ? t('settings.gateway.reconnectNeeded')
                : t('settings.gateway.restartNeeded')}
            </Notice>
          </div>
        ) : null}
      </Card>

      <PairThisDeviceCard />

      {/* Keyed on the saved value: a save or a reset re-seeds the form, while an
          unrelated settings change (a toolbar toggle) leaves an edit alone. */}
      <ConnectionForm
        key={loaded ? JSON.stringify(saved) : 'unloaded'}
        saved={saved}
        onSave={async (next) => {
          await update({ gateway: next })
          toast.success(t('settings.gateway.saved'), { id: 'stg-gateway' })
        }}
      />
    </>
  )
}

/** The managed gateway on the address and token it ships with. */
export function onGatewayDefaults(gw: GatewaySettings): boolean {
  const d = DEFAULT_GATEWAY_SETTINGS
  return (
    gw.mode === 'managed' &&
    gw.scheme === d.scheme &&
    gw.host === d.host &&
    gw.port === d.port &&
    !gw.token &&
    !gw.cliPath
  )
}

const GATEWAY_DRAFT_ID = 'gateway:connection'

function ConnectionForm({
  saved,
  onSave,
}: {
  saved: GatewaySettings
  onSave: (next: GatewaySettings) => Promise<void>
}) {
  // Parked outside the form, so leaving the section or closing the sheet
  // keeps an unsaved address or token for when the page is opened again.
  const { draft, setDraft, revert } = useDraft(GATEWAY_DRAFT_ID, draftFromGateway(saved))
  const [showToken, setShowToken] = useState(false)
  const ids = { host: useId(), port: useId(), token: useId(), cli: useId() }
  // The external endpoint as it was when the user switched away from it, so
  // flipping back to External before saving brings it back.
  const externalEndpoint = useRef<Pick<GatewayDraft, 'scheme' | 'host' | 'port'> | null>(null)

  function changeMode(mode: GatewayDraft['mode']) {
    if (mode === draft.mode) return
    if (draft.mode === 'external') {
      externalEndpoint.current = { scheme: draft.scheme, host: draft.host, port: draft.port }
    }
    const next = switchGatewayMode(draft, mode)
    setDraft(
      mode === 'external' && externalEndpoint.current
        ? { ...next, ...externalEndpoint.current }
        : next,
    )
  }

  const errors = gatewayDraftErrors(draft)
  const dirty = gatewayDirty(saved, draft)
  const canSave = dirty && !errors.host && !errors.port

  async function chooseCli() {
    const picked = await desktopApi().app.chooseFile({
      title: t('settings.gateway.cli.dialogTitle'),
      defaultPath: draft.cliPath || undefined,
    })
    if (picked) setDraft((d) => ({ ...d, cliPath: picked }))
  }

  // Decided from what is saved, not the draft: rows must not fold away
  // under the cursor while someone is editing them.
  const folded = onGatewayDefaults(saved)
  const managed = draft.mode === 'managed'

  const endpointRows = (
    <>
      <Row label={t('settings.gateway.scheme')} help={t('settings.gateway.scheme.help')}>
        <Segmented
          label={t('settings.gateway.scheme')}
          value={draft.scheme}
          options={[
            { value: 'http', label: t('settings.gateway.scheme.http') },
            { value: 'https', label: t('settings.gateway.scheme.https') },
          ]}
          onChange={(scheme) => setDraft((d) => ({ ...d, scheme }))}
        />
      </Row>
      <Row
        label={t('settings.gateway.host')}
        htmlFor={ids.host}
        help={
          errors.host ? (
            <span className="stg-error">{t('settings.gateway.invalid.host')}</span>
          ) : undefined
        }
      >
        <input
          id={ids.host}
          className="mac-input"
          data-mono="true"
          data-invalid={errors.host ? 'true' : undefined}
          aria-invalid={!!errors.host}
          autoComplete="off"
          spellCheck={false}
          value={draft.host}
          onChange={(e) => setDraft((d) => ({ ...d, host: e.target.value }))}
        />
      </Row>
      <Row
        label={t('settings.gateway.port')}
        htmlFor={ids.port}
        help={
          errors.port ? (
            <span className="stg-error">{t('settings.gateway.invalid.port')}</span>
          ) : undefined
        }
      >
        <input
          id={ids.port}
          className="mac-input"
          data-mono="true"
          data-short="true"
          data-invalid={errors.port ? 'true' : undefined}
          aria-invalid={!!errors.port}
          inputMode="numeric"
          autoComplete="off"
          value={draft.port}
          onChange={(e) => setDraft((d) => ({ ...d, port: e.target.value }))}
        />
      </Row>
      <Row
        label={t('settings.gateway.token')}
        htmlFor={ids.token}
        help={t('settings.gateway.token.help')}
      >
        <span className="stg-input-wrap">
          <input
            id={ids.token}
            className="mac-input"
            data-mono="true"
            type={showToken ? 'text' : 'password'}
            autoComplete="off"
            spellCheck={false}
            placeholder={t('settings.gateway.token.placeholder')}
            value={draft.token}
            onChange={(e) => setDraft((d) => ({ ...d, token: e.target.value }))}
          />
          <Button
            variant="ghost"
            size="icon"
            aria-label={
              showToken ? t('settings.gateway.token.hide') : t('settings.gateway.token.show')
            }
            aria-pressed={showToken}
            onClick={() => setShowToken((v) => !v)}
          >
            {showToken ? (
              <EyeOff className="size-3.5 text-muted-foreground" strokeWidth={1.75} aria-hidden />
            ) : (
              <Eye className="size-3.5 text-muted-foreground" strokeWidth={1.75} aria-hidden />
            )}
          </Button>
        </span>
      </Row>
      {managed ? (
        <Row
          label={t('settings.gateway.cli')}
          htmlFor={ids.cli}
          help={t('settings.gateway.cli.help')}
          stack
        >
          <span className="gw-cli">
            <input
              id={ids.cli}
              className="mac-input"
              data-mono="true"
              autoComplete="off"
              spellCheck={false}
              placeholder={t('settings.gateway.cli.auto')}
              value={draft.cliPath}
              onChange={(e) => setDraft((d) => ({ ...d, cliPath: e.target.value }))}
            />
            <Button disabled={!isDesktop()} onClick={() => void chooseCli()}>
              {t('settings.gateway.cli.choose')}
            </Button>
          </span>
        </Row>
      ) : null}
    </>
  )

  return (
    <Card
      title={t('settings.gateway.connection')}
      blurb={t('settings.gateway.connection.blurb')}
      foot={
        <>
          <Button
            disabled={!dirty}
            onClick={(e) => {
              externalEndpoint.current = null
              revert()
              // Reverted, this button greys out; keep focus in the sheet.
              keepFocus(sheetOf(e))
            }}
          >
            {t('settings.revert')}
          </Button>
          <Button
            variant="primary"
            disabled={!canSave}
            onClick={(e) => {
              // The saved form re-mounts with this button: keep focus in the sheet.
              const sheet = sheetOf(e)
              useDraftStore.getState().drop(GATEWAY_DRAFT_ID)
              void onSave(gatewayFromDraft(draft)).then(() => keepFocus(sheet))
            }}
          >
            {t('settings.save')}
          </Button>
        </>
      }
    >
      <Choices
        label={t('settings.gateway.mode')}
        value={draft.mode}
        options={[
          {
            value: 'managed',
            title: t('settings.gateway.mode.managed'),
            blurb: t('settings.gateway.mode.managed.blurb'),
            icon: <Laptop strokeWidth={1.75} aria-hidden />,
            tag: t('settings.gateway.mode.recommended'),
            tagTone: 'ok',
          },
          {
            value: 'external',
            title: t('settings.gateway.mode.external'),
            blurb: t('settings.gateway.mode.external.blurb'),
            icon: <Globe strokeWidth={1.75} aria-hidden />,
          },
        ]}
        onChange={changeMode}
      />
      {folded ? (
        <Disclosure
          title={t('settings.gateway.address')}
          hint={`${gatewayUrl(saved)} · ${t('settings.gateway.address.noToken')}`}
        >
          {endpointRows}
        </Disclosure>
      ) : (
        endpointRows
      )}
    </Card>
  )
}
