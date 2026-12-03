import { useMutation, useQuery } from '@tanstack/react-query'
import {
  ArrowLeft,
  Check,
  Copy,
  ExternalLink,
  Eye,
  EyeOff,
  LoaderCircle,
  Search,
  Star,
} from 'lucide-react'
import { useEffect, useId, useRef, useState } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { configuredProvider, type ProviderSpec, type SetupConfig } from '@/views/setup/logic'
import type { SettingsSnapshot } from '@/views/settings/snapshot'
import { Button } from '~/components/ui/button'
import { t, type MessageKey } from '~/i18n'
import { desktopApi } from '~/lib/desktop-api'
import { useGateway } from '~/stores/gateway'
import {
  customEndpointErrors,
  customEndpointPatch,
  customProviderSpec,
  filterProviders,
  isCustomProvider,
  isLongError,
  isThinkingLevel,
  modelOptions,
  orderProviders,
  probeProblem,
  RECOMMENDED_PROVIDER,
  providerConfigurePayload,
  providerDirty,
  providerDraft,
  providerNeedsKey,
  providerState,
  providerTileState,
  THINKING_LEVELS,
  type CatalogModel,
  type ProviderDraft,
} from '../logic'
import { useDraft, useDraftStore } from '../memory/drafts'
import { Card, Disclosure, Empty, Head, Notice, Pill, Row, Value } from '../parts'
import { providerKeyUrl } from '../provider-links'
import { ProviderLogo } from '../ProviderLogo'
import { PendingRestartNotice } from '../PendingRestartNotice'
import { useConfigSnapshot, withRevision } from '../use-snapshot'
import { clearOnEscape, keepFocus, useArrivalFocus } from './focus'
import { TierModelPicker } from './TierModelPicker'

interface ConfigureResult {
  restartRequired?: boolean
  warnings?: string[]
}
interface SetResult {
  restartRequired?: boolean
}
interface ProbeResult {
  ok: boolean
  models: { id: string; name?: string; contextWindow?: number }[]
  model?: string
  latencyMs?: number
  error: string | null
}

/** The slice of `providers.status` the form reads: does the gateway hold a key? */
interface ProviderStatusResult {
  providers?: { providerId: string; apiKeyEnv?: string; apiKeyConfigured?: boolean }[]
}

/**
 * Which providers' keys the gateway can see, every provider at once (the
 * grid) or one (a form). Under one prefix so a write in Environment
 * refreshes both.
 */
export const PROVIDER_KEYS_KEY = ['settings', 'providerKeys'] as const

/** A provider form's unsaved edit, parked across section switches and sheet close. */
const formDraftId = (providerId: string) => `provider:${providerId}`
/** Which provider's form was open in place of the grid. */
const PICKED_ID = 'providers:picked'

/**
 * Provider id → the environment variable that holds its key, for each
 * provider whose key the gateway's own environment has. The config only
 * names a variable for providers set up through one, so a key exported in
 * the gateway's `.env` is invisible to it; `providers.status` reads the
 * gateway's environment.
 */
export function envKeyedProviders(res: ProviderStatusResult | undefined): Map<string, string> {
  return new Map(
    (res?.providers ?? [])
      .filter((p) => p.apiKeyConfigured && p.apiKeyEnv && p.apiKeyEnv !== 'OAuth')
      .map((p) => [p.providerId, p.apiKeyEnv ?? '']),
  )
}

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}

function fill(key: MessageKey, vars: Record<string, string | number>): string {
  return Object.entries(vars).reduce(
    (text, [name, value]) => text.replace(`{${name}}`, String(value)),
    t(key),
  )
}

/**
 * Who answers: a grid of every runtime-supported provider from the catalog,
 * one active at a time, and the selected one's credentials, connection and
 * default model underneath. Written through `onboarding.provider.configure`
 * with the snapshot revision, exactly as the console's setup does.
 */
export function ProvidersPane() {
  useArrivalFocus('providers')
  const { connected, query, snapshot, reload } = useConfigSnapshot()

  return (
    <>
      <Head title={t('settings.section.providers')} blurb={t('settings.section.providers.blurb')} />
      {!connected ? (
        <Notice tone="info">{t('settings.offline')}</Notice>
      ) : query.isError ? (
        <Notice tone="danger">{t('settings.loadFailed')}</Notice>
      ) : !snapshot ? (
        <div className="flex items-center gap-2 text-muted-foreground">
          <LoaderCircle className="stg-spin size-3.5" strokeWidth={1.75} aria-hidden />
          {t('settings.loading')}
        </div>
      ) : (
        <ProvidersBody snapshot={snapshot} reload={reload} />
      )}
    </>
  )
}

/**
 * The page answers "who answers, and does it work" first: the active
 * provider's card (key, its test, the default model) leads, then the
 * thinking level, then the catalog to switch from. Picking a provider in the
 * catalog swaps the grid for that provider's setup form in the same place,
 * with a way back. With nothing set up yet the catalog comes first, the
 * recommended provider marked.
 */
function ProvidersBody({
  snapshot,
  reload,
}: {
  snapshot: SettingsSnapshot
  reload: () => Promise<void>
}) {
  const rpc = useRpc()
  const config: SetupConfig = snapshot.config ?? {}
  const catalogProviders = (snapshot.catalog?.providers ?? []).filter((p) => p.runtimeSupported)
  const providers = orderProviders(
    catalogProviders.some((p) => isCustomProvider(p.providerId))
      ? catalogProviders
      : [
          ...catalogProviders,
          customProviderSpec(
            t('settings.providers.custom.label'),
            t('settings.providers.custom.need'),
          ),
        ],
  )
  const configured = configuredProvider(snapshot.status ?? {}, config)
  const restartGateway = useGateway((s) => s.restart)
  // A gateway this app spawned is ours to restart: do it, rather than
  // handing the person a "restart to apply" chore.
  const managedGateway = useGateway((s) => s.status.pid !== null)
  const activeSpec = providers.find((p) => p.providerId === configured)
  // The form that was open comes back with its edit when the page is opened
  // again; one opened and left untouched does not.
  const [picked, setPickedState] = useState<string | null>(() => {
    const drafts = useDraftStore.getState().drafts
    const id = drafts[PICKED_ID]
    return typeof id === 'string' && formDraftId(id) in drafts ? id : null
  })
  function setPicked(id: string | null) {
    setPickedState(id)
    if (id) useDraftStore.getState().put(PICKED_ID, id)
    else useDraftStore.getState().drop(PICKED_ID)
  }
  const [filter, setFilter] = useState('')
  const pickedSpec =
    picked && picked !== configured ? providers.find((p) => p.providerId === picked) : undefined
  const switchRef = useRef<HTMLDivElement>(null)
  const backRef = useRef<HTMLButtonElement>(null)

  // Keys in the gateway's environment, for the tiles' "Key ready".
  const envKeys = useQuery({
    queryKey: PROVIDER_KEYS_KEY,
    staleTime: 30_000,
    retry: false,
    queryFn: () => rpc.call<ProviderStatusResult>('providers.status', {}),
  })
  const envKeyed = envKeyedProviders(envKeys.data)

  function pick(id: string | null) {
    const from = picked
    setPicked(id)
    // The form takes the grid's place. When that place is scrolled past, or
    // sits at the very bottom of the sheet, bring its top into view so the
    // swap is seen; otherwise leave the page where it is.
    window.setTimeout(() => {
      const el = switchRef.current
      const main = el?.closest('.stg-main')
      if (!el || !main) return
      const top = el.getBoundingClientRect().top - main.getBoundingClientRect().top
      if (top < 0 || top > main.clientHeight - 200) el.scrollIntoView?.({ block: 'start' })
    }, 0)
    // The control that was clicked is gone with the grid (or the form): keep
    // keyboard focus on the swap, on its way back, so Escape still works.
    keepFocus(switchRef.current, () =>
      id
        ? backRef.current
        : switchRef.current?.querySelector<HTMLElement>(
            `[data-testid="provider-tile-${from ?? ''}"]`,
          ),
    )
  }

  const save = useMutation({
    mutationFn: (draft: ProviderDraft) =>
      isCustomProvider(draft.providerId)
        ? rpc.call<ConfigureResult>(
            'config.patch',
            withRevision(snapshot, customEndpointPatch(draft, configured === draft.providerId)),
          )
        : rpc.call<ConfigureResult>(
            'onboarding.provider.configure',
            withRevision(snapshot, providerConfigurePayload(draft)),
          ),
    onSuccess: async (res, draft) => {
      for (const w of res?.warnings ?? []) toast.warning(w)
      useDraftStore.getState().drop(formDraftId(draft.providerId))
      setPicked(null)
      setFilter('')
      keepFocus(switchRef.current)
      if (res?.restartRequired && managedGateway) {
        toast.success(t('settings.providers.savedRestarting'), { id: 'stg-provider' })
        await restartGateway()
      } else {
        toast.success(
          res?.restartRequired ? t('settings.restartRequired') : t('settings.providers.saved'),
          { id: 'stg-provider' },
        )
      }
      await reload()
      // The saved form re-mounts on the new revision; keep focus in the sheet.
      keepFocus(switchRef.current)
    },
    onError: (err) =>
      toast.error(`${t('settings.saveFailed')}: ${errorText(err)}`, { id: 'stg-provider-err' }),
  })

  const setThinking = useMutation({
    mutationFn: (value: string | null) =>
      rpc.call<SetResult>('config.set', withRevision(snapshot, { path: 'llm.thinking', value })),
    onSuccess: async (res) => {
      toast.success(res?.restartRequired ? t('settings.restartRequired') : t('settings.saved'), {
        id: 'stg-thinking',
      })
      await reload()
    },
    onError: (err) =>
      toast.error(`${t('settings.saveFailed')}: ${errorText(err)}`, { id: 'stg-thinking-err' }),
  })

  const thinking = isThinkingLevel(config.llm?.thinking) ? config.llm.thinking : ''
  const blocked = Boolean(snapshot.writeBlocked)
  const others = providers.filter((p) => p.providerId !== configured)
  const shown = filterProviders(others, filter)
  const firstRun = !activeSpec

  return (
    <>
      {snapshot.writeBlocked ? (
        <Notice tone="danger">{t('settings.writeBlocked')}</Notice>
      ) : snapshot.pendingRestart ? (
        <PendingRestartNotice />
      ) : null}

      {activeSpec ? (
        // Keyed on the revision so a save re-seeds the form.
        <ProviderForm
          key={`${activeSpec.providerId}:${snapshot.revision ?? ''}`}
          draftId={formDraftId(activeSpec.providerId)}
          config={config}
          spec={activeSpec}
          configured={configured}
          keyDetail={snapshot.status?.sectionDetails?.llm?.detail}
          saving={save.isPending}
          disabled={blocked}
          onSave={(draft) => save.mutate(draft)}
        />
      ) : configured ? (
        <Notice tone="info">{fill('settings.providers.unlisted', { provider: configured })}</Notice>
      ) : null}

      {activeSpec ? (
        <Card>
          <Row label={t('settings.models.thinking')} help={t('settings.models.thinking.help')}>
            <select
              className="mac-select"
              data-compact="true"
              aria-label={t('settings.models.thinking')}
              value={thinking}
              disabled={blocked}
              aria-busy={setThinking.isPending || undefined}
              onChange={(e) => {
                // Not disabled while saving (that drops focus out of the sheet).
                if (!setThinking.isPending) setThinking.mutate(e.target.value || null)
              }}
            >
              <option value="">{t('settings.models.thinking.auto')}</option>
              {THINKING_LEVELS.map((level) => (
                <option key={level} value={level}>
                  {t(`settings.models.thinking.${level}`)}
                </option>
              ))}
            </select>
          </Row>
        </Card>
      ) : null}

      <div className="prov-switch" ref={switchRef}>
        {pickedSpec ? (
          <>
            <button
              ref={backRef}
              type="button"
              className="prov-back app-no-drag"
              onClick={() => {
                // Back to the grid leaves that provider unpicked: its edit goes too.
                if (picked) useDraftStore.getState().drop(formDraftId(picked))
                pick(null)
              }}
            >
              <ArrowLeft className="size-3.5" strokeWidth={2} aria-hidden />
              {t('settings.providers.back')}
            </button>
            <ProviderForm
              key={`${pickedSpec.providerId}:${snapshot.revision ?? ''}`}
              draftId={formDraftId(pickedSpec.providerId)}
              config={config}
              spec={pickedSpec}
              configured={configured}
              saving={save.isPending}
              disabled={blocked}
              onSave={(draft) => save.mutate(draft)}
            />
          </>
        ) : (
          <Card
            title={firstRun ? t('settings.providers.choose') : t('settings.providers.switch')}
            blurb={
              firstRun ? t('settings.providers.choose.blurb') : t('settings.providers.switch.blurb')
            }
            action={
              <label className="mac-search prov-filter">
                <Search className="size-3.5" strokeWidth={2} aria-hidden />
                <input
                  type="search"
                  className="app-no-drag"
                  value={filter}
                  placeholder={t('settings.providers.filter')}
                  aria-label={t('settings.providers.filter')}
                  autoComplete="off"
                  spellCheck={false}
                  onChange={(e) => setFilter(e.target.value)}
                  onKeyDown={(e) => clearOnEscape(e, filter, () => setFilter(''))}
                />
              </label>
            }
          >
            {shown.length === 0 ? (
              <Empty
                title={t('settings.providers.filter.empty')}
                body={t('settings.providers.filter.empty.body')}
                action={
                  <Button onClick={() => setFilter('')}>
                    {t('settings.providers.filter.clear')}
                  </Button>
                }
              />
            ) : (
              <div className="prov-grid" role="list" aria-label={t('settings.providers.pick')}>
                {shown.map((p) => (
                  <ProviderTile
                    key={p.providerId}
                    spec={p}
                    envKey={envKeyed.get(p.providerId)}
                    highlight={firstRun && p.providerId === RECOMMENDED_PROVIDER}
                    onPick={() => pick(p.providerId)}
                  />
                ))}
              </div>
            )}
          </Card>
        )}
      </div>
    </>
  )
}

function ProviderTile({
  spec,
  envKey,
  highlight,
  onPick,
}: {
  spec: ProviderSpec
  /** The variable holding this provider's key in the gateway's environment, when set. */
  envKey?: string
  highlight: boolean
  onPick: () => void
}) {
  const state = providerTileState(spec, Boolean(envKey))
  const label = spec.label ?? spec.providerId
  return (
    <div role="listitem" className="prov-cell">
      <button
        type="button"
        className="prov-tile app-no-drag"
        data-recommended={highlight ? 'true' : undefined}
        data-testid={`provider-tile-${spec.providerId}`}
        onClick={onPick}
      >
        <ProviderLogo id={spec.providerId} label={label} size={28} />
        <span className="prov-tile__name" title={label}>
          {label}
        </span>
        <span className="prov-tile__meta" data-state={state}>
          {highlight ? (
            // First run: the one to start with. Its border says so too.
            <span className="prov-tile__state" data-tone="ok">
              <Star className="size-3" strokeWidth={2.25} aria-hidden />
              {t('settings.providers.state.recommended')}
            </span>
          ) : state === 'keyReady' ? (
            <span
              className="prov-tile__state"
              data-tone="ok"
              title={fill('settings.providers.state.keyReady.title', { env: envKey ?? '' })}
            >
              <Check className="size-3" strokeWidth={2.5} aria-hidden />
              {t('settings.providers.state.keyReady')}
            </span>
          ) : state === 'local' ? (
            <span className="prov-tile__state">{t('settings.providers.state.local')}</span>
          ) : state === 'custom' ? (
            <span className="prov-tile__state">{t('settings.providers.custom.state')}</span>
          ) : state === 'noKey' ? (
            <span className="prov-tile__state">{t('settings.providers.state.noKey')}</span>
          ) : (
            <span className="prov-tile__state" data-tone="dim">
              {t('settings.providers.state.needsKey')}
            </span>
          )}
        </span>
      </button>
    </div>
  )
}

/**
 * A form's draft: parked under `id` when given (Settings keeps an edit across
 * section switches and sheet close), plain component state otherwise (the
 * first-run setup step, which saves or moves on).
 */
function useFormDraft<T>(id: string | undefined, saved: T) {
  const parked = useDraft(id ?? '', saved)
  const [local, setLocal] = useState<T>(saved)
  if (id) return { draft: parked.draft, setDraft: parked.setDraft, revert: parked.revert }
  return { draft: local, setDraft: setLocal, revert: () => setLocal(saved) }
}

export function ProviderForm({
  config,
  spec,
  configured,
  keyDetail,
  saving,
  disabled,
  onSave,
  submitLabel,
  draftId,
}: {
  /** Park unsaved edits under this id (Settings); without one the form keeps them itself. */
  draftId?: string
  config: SetupConfig
  spec: ProviderSpec
  configured: string
  keyDetail?: string
  saving: boolean
  disabled: boolean
  onSave: (draft: ProviderDraft) => void
  /** Overrides the primary button's label (first run: "Save and continue"). */
  submitLabel?: string
}) {
  const rpc = useRpc()
  const ids = { key: useId(), env: useId(), url: useId(), proxy: useId(), model: useId() }
  const saved = providerDraft(config, spec)
  const { draft, setDraft, revert } = useFormDraft(draftId, saved)
  const [showKey, setShowKey] = useState(false)
  const label = spec.label ?? spec.providerId
  const switching = spec.providerId !== configured
  const dirty = switching || providerDirty(saved, draft)
  const custom = isCustomProvider(spec.providerId)
  const needsKey = providerNeedsKey(draft, spec, config)
  const customErrors = custom ? customEndpointErrors(draft) : {}
  const invalid = Boolean(customErrors.baseUrl || customErrors.model)
  const state = providerState(spec, config, configured)
  const hasStoredKey = state.active && Boolean(config.llm?.api_key)
  // The config only names an env var when this provider was set up through
  // one; a key exported in the gateway's environment (OPENAI_API_KEY in
  // ~/.agentos/.env) is invisible to it. Ask the gateway, which reads its
  // own environment, so that key is tried too.
  const keyStatus = useQuery({
    queryKey: [...PROVIDER_KEYS_KEY, spec.providerId],
    enabled: !custom && Boolean(spec.requiresApiKey),
    staleTime: 60_000,
    retry: false,
    queryFn: () =>
      rpc.call<ProviderStatusResult>('providers.status', { provider: spec.providerId }),
  })
  const statusRow = keyStatus.data?.providers?.find((p) => p.providerId === spec.providerId)
  const gatewayEnvKey =
    Boolean(statusRow?.apiKeyConfigured) &&
    Boolean(statusRow?.apiKeyEnv) &&
    statusRow?.apiKeyEnv === saved.apiKeyEnv.trim()
  const hasEnvKey =
    (state.active && Boolean(config.llm?.api_key_env) && !config.llm?.api_key) ||
    (!state.active && Boolean(state.profile?.api_key_env)) ||
    (!hasStoredKey && gatewayEnvKey)

  const models = useQuery({
    queryKey: ['settings', 'models', spec.providerId],
    staleTime: 60_000,
    retry: false,
    queryFn: () => rpc.call<CatalogModel[]>('models.list', { provider: spec.providerId }),
  })
  const modelListId = useId()

  // "Test key": one round trip to the provider with the key as typed — its
  // model list, then a 1-token turn — so a wrong key shows up here, not on
  // the first message, and the model menu is the provider's own list.
  const probe = useMutation({
    mutationFn: () =>
      rpc.call<ProbeResult>('providers.probe', {
        providerId: spec.providerId,
        apiKey: draft.apiKey.trim() || undefined,
        apiKeyEnv: draft.apiKeyEnv.trim() || undefined,
        baseUrl: draft.baseUrl.trim() || undefined,
        model: draft.model.trim() || undefined,
      }),
  })
  const probed = probe.data
  const probeVerdict: 'idle' | 'checking' | 'ok' | 'bad' = probe.isPending
    ? 'checking'
    : probe.isError
      ? 'bad'
      : probed
        ? probed.ok
          ? 'ok'
          : 'bad'
        : 'idle'
  const probeError = probe.error
    ? probe.error instanceof Error
      ? probe.error.message
      : String(probe.error)
    : (probed?.error ?? '')
  // A stored or env key can be tried without typing anything: do it once,
  // so the model menu is populated the moment the form opens.
  const canAutoProbe = !custom && (hasStoredKey || hasEnvKey)
  const runProbe = probe.mutate
  useEffect(() => {
    if (canAutoProbe) runProbe()
  }, [canAutoProbe, runProbe])

  const providerModels: CatalogModel[] = (probed?.models ?? []).map((m) => ({
    id: m.id,
    name: m.name ?? m.id,
    provider: spec.providerId,
  }))
  const catalogModels = providerModels.length > 0 ? providerModels : (models.data ?? [])
  const options = modelOptions(catalogModels, spec.providerId, draft.model)
  // A provider without a key has no live catalog: nothing to check the model against.
  const hasCatalog = catalogModels.length > 0
  const keyUrl = providerKeyUrl(spec.providerId)

  const keyHelp = needsKey
    ? t('settings.providers.key.missing')
    : hasEnvKey
      ? `${t('settings.providers.key.env')} ${state.active ? (keyDetail ?? '') : ''}`.trim()
      : hasStoredKey
        ? t('settings.providers.key.saved')
        : undefined

  return (
    <Card
      title={label}
      icon={<ProviderLogo id={spec.providerId} label={label} size={36} />}
      blurb={
        <>
          {custom
            ? ''
            : spec.deployment === 'local'
              ? `${t('settings.providers.deployment.local')} `
              : `${t('settings.providers.deployment.cloud')} `}
          {spec.whatYouNeed?.join(' ') ?? ''}
          {keyUrl ? (
            <>
              {' '}
              <button
                type="button"
                className="prov-keylink"
                onClick={() => void desktopApi().app.openExternal(keyUrl)}
              >
                {t('settings.providers.key.get')}
                <ExternalLink className="size-3" strokeWidth={2} aria-hidden />
              </button>
            </>
          ) : null}
        </>
      }
      action={
        <span className="flex items-center gap-2">
          {state.active ? <Pill tone="ok">{t('settings.providers.state.active')}</Pill> : null}
          {spec.routerSupported ? (
            <Pill tone="primary">{t('settings.providers.routerOk')}</Pill>
          ) : (
            <Pill>{t('settings.providers.directOnly')}</Pill>
          )}
        </span>
      }
      footNote={
        switching
          ? custom
            ? t('settings.providers.custom.switchNote')
            : t('settings.providers.switchNote')
          : undefined
      }
      foot={
        <>
          <Button
            disabled={!providerDirty(saved, draft) || saving}
            onClick={() => {
              revert()
              setShowKey(false)
            }}
          >
            {t('settings.revert')}
          </Button>
          <Button
            variant="primary"
            disabled={!dirty || saving || needsKey || invalid || disabled}
            onClick={() => onSave(draft)}
          >
            {submitLabel ??
              (switching ? `${t('settings.providers.switchTo')} ${label}` : t('settings.save'))}
          </Button>
        </>
      }
    >
      {custom ? (
        <Row
          label={t('settings.providers.baseUrl')}
          htmlFor={ids.url}
          help={
            customErrors.baseUrl && draft.baseUrl ? (
              <span className="stg-error">{t('settings.providers.custom.baseUrl.invalid')}</span>
            ) : (
              t('settings.providers.custom.baseUrl.help')
            )
          }
          stack
        >
          <input
            id={ids.url}
            className="mac-input"
            data-mono="true"
            data-invalid={customErrors.baseUrl && draft.baseUrl ? 'true' : undefined}
            autoComplete="off"
            spellCheck={false}
            placeholder="http://localhost:8000/v1"
            value={draft.baseUrl}
            disabled={disabled}
            onChange={(e) => setDraft((d) => ({ ...d, baseUrl: e.target.value }))}
          />
        </Row>
      ) : null}

      {spec.requiresApiKey || custom ? (
        <Row
          label={t('settings.providers.key')}
          htmlFor={ids.key}
          help={
            <>
              {custom && !keyHelp ? (
                t('settings.providers.custom.key.help')
              ) : keyHelp ? (
                <span className={needsKey ? 'stg-error' : undefined}>{keyHelp}</span>
              ) : null}
              {probeVerdict === 'checking' || probeVerdict === 'ok' ? (
                <span className="prov-probe" data-verdict={probeVerdict} data-testid="key-probe">
                  {probeVerdict === 'checking' ? (
                    <>
                      <LoaderCircle className="stg-spin size-3" strokeWidth={2} aria-hidden />
                      {t('settings.providers.key.testing')}
                    </>
                  ) : (
                    <>
                      <Check className="size-3" strokeWidth={2.5} aria-hidden />
                      {t('settings.providers.key.works')}
                      {probed?.models.length
                        ? ` ${probed.models.length} ${t('settings.providers.key.worksModels')}`
                        : ''}
                    </>
                  )}
                </span>
              ) : null}
            </>
          }
          align="start"
        >
          <span className="stg-input-wrap">
            <input
              id={ids.key}
              className="mac-input"
              data-mono="true"
              type={showKey ? 'text' : 'password'}
              autoComplete="off"
              spellCheck={false}
              placeholder={
                hasStoredKey || hasEnvKey
                  ? t('settings.providers.key.placeholder.saved')
                  : t('settings.providers.key.placeholder.new')
              }
              value={draft.apiKey}
              disabled={disabled}
              onChange={(e) => setDraft((d) => ({ ...d, apiKey: e.target.value }))}
            />
            <Button
              variant="ghost"
              size="icon"
              aria-label={
                showKey ? t('settings.providers.key.hide') : t('settings.providers.key.show')
              }
              aria-pressed={showKey}
              onClick={() => setShowKey((v) => !v)}
            >
              {showKey ? (
                <EyeOff className="size-3.5 text-muted-foreground" strokeWidth={1.75} aria-hidden />
              ) : (
                <Eye className="size-3.5 text-muted-foreground" strokeWidth={1.75} aria-hidden />
              )}
            </Button>
          </span>
          <Button
            disabled={
              disabled ||
              probe.isPending ||
              (Boolean(spec.requiresApiKey) && !draft.apiKey.trim() && !hasStoredKey && !hasEnvKey)
            }
            onClick={() => probe.mutate()}
            data-testid="key-probe-button"
          >
            {probe.isPending
              ? t('settings.providers.key.testing')
              : t('settings.providers.key.test')}
          </Button>
        </Row>
      ) : null}
      {probeVerdict === 'bad' ? (
        <div className="prov-check" data-testid="key-probe" data-verdict="bad">
          <ProbeFailure raw={probeError} />
        </div>
      ) : null}

      {custom ? (
        <Row
          label={t('settings.providers.custom.model')}
          htmlFor={ids.model}
          help={
            customErrors.model && draft.baseUrl.trim() ? (
              <span className="stg-error">{t('settings.providers.custom.model.missing')}</span>
            ) : (
              t('settings.providers.custom.model.help')
            )
          }
        >
          <input
            id={ids.model}
            className="mac-input"
            data-mono="true"
            autoComplete="off"
            spellCheck={false}
            list={hasCatalog ? modelListId : undefined}
            placeholder="llama-3.3-70b"
            value={draft.model}
            disabled={disabled}
            onChange={(e) => setDraft((d) => ({ ...d, model: e.target.value }))}
          />
          {hasCatalog ? (
            <datalist id={modelListId}>
              {options.map((opt) => (
                <option key={opt.id} value={opt.id} />
              ))}
            </datalist>
          ) : null}
        </Row>
      ) : null}

      {!custom ? (
        <Row
          label={t('settings.providers.model')}
          help={
            <>
              <span>{t('settings.providers.model.help')}</span>
              {hasCatalog ? (
                <span>
                  {fill(
                    providerModels.length > 0
                      ? 'settings.providers.catalog.live'
                      : 'settings.providers.catalog',
                    { n: catalogModels.length },
                  )}
                </span>
              ) : null}
            </>
          }
          align="start"
        >
          <TierModelPicker
            label={t('settings.providers.model')}
            value={draft.model}
            options={options.map((o) => ({
              id: o.id,
              name: o.title,
              custom: o.custom,
              label: o.label,
            }))}
            optionLabel={(o) =>
              o.custom && hasCatalog
                ? `${o.label}  (${t('settings.providers.model.custom')})`
                : o.label
            }
            optionTitle={(o) => o.name || undefined}
            emptyLabel={t('settings.providers.model.none')}
            status={null}
            disabled={disabled || (models.isPending && !hasCatalog)}
            onChange={(model) => setDraft((d) => ({ ...d, model }))}
          />
        </Row>
      ) : null}

      <Disclosure
        title={t('settings.providers.connection')}
        hint={
          <Value>
            {custom
              ? draft.proxy || t('settings.providers.connection.direct')
              : draft.baseUrl || spec.defaultBaseUrl || '—'}
          </Value>
        }
      >
        {!custom ? (
          <Row label={t('settings.providers.baseUrl')} htmlFor={ids.url} stack>
            <input
              id={ids.url}
              className="mac-input"
              data-mono="true"
              autoComplete="off"
              spellCheck={false}
              placeholder={spec.defaultBaseUrl || ''}
              value={draft.baseUrl}
              disabled={disabled}
              onChange={(e) => setDraft((d) => ({ ...d, baseUrl: e.target.value }))}
            />
          </Row>
        ) : null}
        {spec.requiresApiKey ? (
          <Row
            label={t('settings.providers.keyEnv')}
            help={t('settings.providers.keyEnv.help')}
            htmlFor={ids.env}
          >
            <input
              id={ids.env}
              className="mac-input"
              data-mono="true"
              autoComplete="off"
              spellCheck={false}
              placeholder={spec.envKey || ''}
              value={draft.apiKeyEnv}
              disabled={disabled || Boolean(draft.apiKey.trim())}
              onChange={(e) => setDraft((d) => ({ ...d, apiKeyEnv: e.target.value }))}
            />
          </Row>
        ) : null}
        <Row
          label={t('settings.providers.proxy')}
          help={t('settings.providers.proxy.help')}
          htmlFor={ids.proxy}
        >
          <input
            id={ids.proxy}
            className="mac-input"
            data-mono="true"
            autoComplete="off"
            spellCheck={false}
            placeholder="http://127.0.0.1:7890"
            value={draft.proxy}
            disabled={disabled}
            onChange={(e) => setDraft((d) => ({ ...d, proxy: e.target.value }))}
          />
        </Row>
      </Disclosure>
    </Card>
  )
}

/**
 * A failed key test: one sentence saying what it most likely means, then
 * the provider's own words in a small selectable block (folded to three
 * lines when long), since that is what a support request needs.
 */
export function ProbeFailure({ raw }: { raw: string }) {
  const [open, setOpen] = useState(false)
  const long = isLongError(raw)
  return (
    <Notice tone="danger">
      <span className="prov-fail">
        <span className="prov-fail__title">
          {t(`settings.providers.problem.${probeProblem(raw)}`)}
        </span>
        {raw ? (
          <code className="prov-fail__raw" data-clamped={long && !open ? 'true' : undefined}>
            {raw}
          </code>
        ) : null}
        {raw ? (
          <span className="prov-fail__actions">
            {long ? (
              <button
                type="button"
                className="prov-fail__link app-no-drag"
                aria-expanded={open}
                onClick={() => setOpen((v) => !v)}
              >
                {open ? t('settings.providers.problem.less') : t('settings.providers.problem.more')}
              </button>
            ) : null}
            <button
              type="button"
              className="prov-fail__link app-no-drag"
              onClick={() => {
                void navigator.clipboard?.writeText(raw)
                toast.success(t('settings.copied'), { id: 'stg-copy' })
              }}
            >
              <Copy className="size-3" strokeWidth={2} aria-hidden />
              {t('settings.providers.problem.copy')}
            </button>
          </span>
        ) : null}
      </span>
    </Notice>
  )
}
