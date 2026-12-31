import '../agents.css'
import '../mcp.css'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ChevronRight,
  ExternalLink,
  LoaderCircle,
  Plug,
  RefreshCw,
  Server,
  Terminal,
  Trash2,
} from 'lucide-react'
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { ModalShell } from '@/components/ModalShell'
import { useConnection } from '@/stores/connection'
import { transportLabel } from '@/views/mcp/logic'
import { isMethodNotFoundRpcError, type SettingsSnapshot } from '@/views/settings/snapshot'
import { Button } from '~/components/ui/button'
import { Switch } from '~/components/ui/switch'
import { t, type MessageKey } from '~/i18n'
import { desktopApi } from '~/lib/desktop-api'
import { useGateway } from '~/stores/gateway'
import {
  applyDraft,
  draftPatches,
  EMPTY_DRAFT,
  followUps,
  hasDuplicateNames,
  isDirty,
  isEnabled,
  pruneDraft,
  savedSettings,
  serverState,
  serverTarget,
  toolRows,
  type McpDraft,
  type McpRetry,
  type McpServer,
  type McpState,
  type McpStatus,
} from '../mcp/logic'
import { useDraft } from '../memory/drafts'
import { Card, Empty, Head, Notice, Pill, Row, type Tone } from '../parts'
import { PendingRestartNotice } from '../PendingRestartNotice'
import { SNAPSHOT_KEY, useConfigSnapshot, withRevision } from '../use-snapshot'
import { keepFocus, useArrivalFocus } from './focus'

type Action = 'connect' | 'disconnect'

interface StatusResponse {
  servers?: McpStatus[]
}

const TONE: Record<McpState, Tone | undefined> = {
  connected: 'ok',
  signIn: 'warn',
  retrying: 'warn',
  disabled: undefined,
  paused: undefined,
  disconnected: undefined,
  unknown: undefined,
}

/** The sentence under a server's name, where its state needs one. */
const STATE_HELP: Partial<Record<McpState, MessageKey>> = {
  disabled: 'settings.mcp.state.disabled.help',
  paused: 'settings.mcp.state.paused.help',
  signIn: 'settings.mcp.state.signIn.help',
  disconnected: 'settings.mcp.state.disconnected.help',
}

function fill(key: MessageKey, vars: Record<string, string | number>): string {
  return Object.entries(vars).reduce(
    (text, [name, value]) => text.replace(`{${name}}`, () => String(value)),
    t(key),
  )
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/** The gateway the app talks to: a reply that comes after a switch is another one's. */
const gatewayNow = () => useGateway.getState().status.url

function openConsole() {
  const url = gatewayNow()
  if (url) void desktopApi().app.openExternal(url)
}

/**
 * Settings › MCP: the servers the gateway connects to. The runtime switch, a
 * server's own switch and Remove are configuration and wait for Save; Connect
 * and Disconnect act on the running gateway at once and last until it stops.
 * Adding, editing and signing in are the web console's.
 */
export function McpPane() {
  useArrivalFocus('mcp')
  const queryClient = useQueryClient()
  const { connected, query, snapshot, reload } = useConfigSnapshot()
  const url = useGateway((s) => s.status.url) ?? ''

  // Another gateway: what is on screen was the last one's.
  const shownUrl = useRef(url)
  useEffect(() => {
    if (shownUrl.current === url) return
    shownUrl.current = url
    void queryClient.resetQueries({ queryKey: SNAPSHOT_KEY })
  }, [url, queryClient])

  return (
    <>
      <Head
        title={t('settings.section.mcp')}
        blurb={t('settings.section.mcp.blurb')}
        action={
          <Button disabled={!url} onClick={openConsole}>
            <ExternalLink className="size-3.5" strokeWidth={2} aria-hidden />
            {t('settings.mcp.console')}
          </Button>
        }
      />
      {!connected ? (
        <Notice tone="info">{t('settings.offline')}</Notice>
      ) : query.isError ? (
        <Notice
          tone="danger"
          action={<Button onClick={() => void reload()}>{t('settings.mcp.retry')}</Button>}
        >
          {t('settings.loadFailed')}
        </Notice>
      ) : !snapshot ? (
        <div className="flex items-center gap-2 text-muted-foreground">
          <LoaderCircle className="stg-spin size-3.5" strokeWidth={1.75} aria-hidden />
          {t('settings.loading')}
        </div>
      ) : (
        // Its own state per gateway: no edit, question or error is carried over.
        <McpBody key={url} url={url} snapshot={snapshot} reload={reload} />
      )}
    </>
  )
}

function McpBody({
  url,
  snapshot,
  reload,
}: {
  url: string
  snapshot: SettingsSnapshot
  reload: () => Promise<void>
}) {
  const rpc = useRpc()
  const connected = useConnection((s) => s.state === 'connected')
  const runtimeId = useId()
  const listRef = useRef<HTMLDivElement>(null)

  const saved = useMemo(() => savedSettings(snapshot), [snapshot])
  const { draft: parked, setDraft, revert } = useDraft<McpDraft>(`mcp:${url}`, EMPTY_DRAFT)
  const draft = useMemo(() => pruneDraft(saved, parked), [saved, parked])
  const next = applyDraft(saved, draft)

  const [busy, setBusy] = useState<Record<string, Action>>({})
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [removing, setRemoving] = useState<string | null>(null)

  const status = useQuery<StatusResponse>({
    queryKey: ['settings', 'mcp', 'status', url],
    enabled: connected,
    retry: false,
    refetchOnWindowFocus: false,
    queryFn: async () => (await rpc.call<StatusResponse | null>('mcp.status')) ?? {},
  })
  const refetchStatus = status.refetch
  const statusKnown = status.isSuccess
  const statusOf = (name: string) => status.data?.servers?.find((s) => s.name === name)

  const dirty = isDirty(draft)
  const refresh = useCallback(
    () => Promise.all([reload(), refetchStatus()]),
    [reload, refetchStatus],
  )

  // Back from the web console, where a server was added or signed in to.
  useEffect(() => {
    const onFocus = () => {
      if (useConnection.getState().state !== 'connected') return
      void refresh()
    }
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [refresh])

  function edit(change: Partial<McpDraft>) {
    save.reset()
    setDraft(
      pruneDraft(saved, {
        ...draft,
        ...change,
        revision: draft.revision ?? snapshot.revision ?? null,
      }),
    )
  }

  /** Back on a server's row once the control that held focus is gone or greyed out. */
  function focusRow(name: string) {
    keepFocus(listRef.current, () => {
      const rows = listRef.current?.querySelectorAll<HTMLElement>('[data-server]') ?? []
      const row = Array.from(rows).find((el) => el.dataset.server === name)
      return row?.querySelector<HTMLElement>('button:not(:disabled)')
    })
  }

  /** Connect or disconnect now. *asked*: by a button, so it says how it went. */
  async function act(
    name: string,
    action: Action,
    { asked, forgetUrl }: { asked: boolean; forgetUrl?: string | null },
  ) {
    const gateway = gatewayNow()
    setBusy((b) => ({ ...b, [name]: action }))
    setErrors((all) => without(all, name))
    let failure: string | null = null
    try {
      if (action === 'connect') {
        const res = await rpc.call<{ connected?: boolean }>('mcp.connect', { name })
        // Without a sign-in it does not connect; the row says so once read again.
        if (asked && res?.connected) toast.success(fill('settings.mcp.toast.connected', { name }))
      } else {
        const disconnect = () => rpc.call('mcp.disconnect', { name })
        // Removed: its saved sign-in goes too, which disconnects as well. The gateway
        // has no entry any more to look the URL up in; an older one refuses it.
        await (forgetUrl
          ? rpc.call('mcp.oauth.clear', { name, url: forgetUrl }).catch(disconnect)
          : disconnect())
        if (asked) toast.success(fill('settings.mcp.toast.disconnected', { name }))
      }
    } catch (error) {
      failure = errorText(error)
    }
    if (gatewayNow() !== gateway) return
    if (failure !== null) {
      const message = failure
      setErrors((all) => ({ ...all, [name]: message }))
    }
    await refetchStatus()
    setBusy((b) => without(b, name))
    if (asked) focusRow(name)
  }

  const save = useMutation({
    mutationFn: async (change: { patches: Record<string, unknown> }) => {
      await rpc.call('config.patch', withRevision(snapshot, { patches: change.patches }))
    },
    onMutate: () => ({ gateway: gatewayNow(), plan: followUps(saved, draft) }),
    onSuccess: async (_res, _change, { gateway, plan }) => {
      if (gatewayNow() === gateway) await reload()
      revert()
      if (gatewayNow() !== gateway) return
      toast.success(t('settings.mcp.saved'), { id: 'stg-mcp' })
      keepFocus(listRef.current)
      // Saved is saved: a server that then fails to connect says so in its row.
      for (const name of plan.disconnect) {
        void act(name, 'disconnect', { asked: false, forgetUrl: plan.forget[name] })
      }
      for (const name of plan.connect) void act(name, 'connect', { asked: false })
    },
    // Read again: when the file moved on, the page then says that.
    onError: () => void reload(),
  })
  const saving = save.isPending

  const blocked = Boolean(snapshot.writeBlocked)
  const duplicates = hasDuplicateNames(saved.servers)
  const conflict =
    dirty &&
    !saving &&
    Boolean(draft.revision && snapshot.revision && draft.revision !== snapshot.revision)
  const locked = blocked || saving
  const refreshing = status.isFetching

  return (
    <>
      {blocked ? (
        <Notice tone="danger">{t('settings.writeBlocked')}</Notice>
      ) : snapshot.pendingRestart ? (
        <PendingRestartNotice />
      ) : null}
      {conflict ? (
        <Notice
          action={
            <Button onClick={() => setDraft({ ...draft, revision: snapshot.revision ?? null })}>
              {t('settings.mcp.conflict.keep')}
            </Button>
          }
        >
          {t('settings.mcp.conflict')}
        </Notice>
      ) : null}
      {duplicates ? <Notice>{t('settings.mcp.duplicates')}</Notice> : null}
      {status.isError ? (
        <Notice tone="danger">
          {isMethodNotFoundRpcError(status.error)
            ? t('settings.mcp.statusMissing')
            : `${t('settings.mcp.statusFailed')}: ${errorText(status.error)}`}
        </Notice>
      ) : null}

      <Card title={t('settings.mcp.runtime')}>
        <Row
          label={t('settings.mcp.runtime.row')}
          help={t('settings.mcp.runtime.help')}
          htmlFor={runtimeId}
        >
          <Switch
            id={runtimeId}
            checked={next.enabled}
            disabled={locked}
            onCheckedChange={(enabled) => edit({ enabled })}
          />
        </Row>
      </Card>

      <Card
        title={t('settings.mcp.servers')}
        blurb={t('settings.mcp.servers.blurb')}
        action={
          <Button
            disabled={refreshing}
            onClick={() => {
              setErrors({})
              void refresh()
            }}
          >
            <RefreshCw
              className={refreshing ? 'size-3.5 stg-spin' : 'size-3.5'}
              strokeWidth={2}
              aria-hidden
            />
            {t('settings.mcp.refresh')}
          </Button>
        }
        footNote={
          save.isError ? (
            <span className="stg-error" role="alert">
              {`${t('settings.saveFailed')}: ${errorText(save.error)}`}
            </span>
          ) : dirty ? (
            t('settings.mcp.saveNote')
          ) : (
            t('settings.mcp.manage')
          )
        }
        foot={
          dirty ? (
            <>
              <Button
                disabled={saving}
                onClick={() => {
                  save.reset()
                  revert()
                  keepFocus(listRef.current)
                }}
              >
                {t('settings.revert')}
              </Button>
              <Button
                variant="primary"
                disabled={locked || conflict}
                onClick={() => save.mutate({ patches: draftPatches(saved, draft) })}
              >
                {saving ? t('settings.mcp.saving') : t('settings.save')}
              </Button>
            </>
          ) : undefined
        }
      >
        <div ref={listRef}>
          {saved.servers.length === 0 ? (
            <Empty
              icon={<Plug strokeWidth={1.75} />}
              title={t('settings.mcp.empty.title')}
              body={t('settings.mcp.empty.body')}
            />
          ) : (
            <ul className="agt-list" aria-label={t('settings.mcp.servers')}>
              {saved.servers.map((server, index) => (
                <ServerRow
                  key={duplicates ? `${index}:${server.name}` : server.name}
                  server={server}
                  status={statusOf(server.name)}
                  state={serverState(server, statusOf(server.name), {
                    runtimeOn: saved.enabled,
                    statusKnown,
                  })}
                  staged={
                    draft.removed.includes(server.name) ? 'remove' : draft.switches[server.name]
                  }
                  // Connect works on what is saved, so a pending change comes first.
                  mayAct={connected && !saving && !duplicates && draft.enabled === null}
                  mayEdit={!locked && !duplicates}
                  busy={busy[server.name]}
                  error={errors[server.name]}
                  onSwitch={(on) => edit({ switches: { ...draft.switches, [server.name]: on } })}
                  onAct={(action) => void act(server.name, action, { asked: true })}
                  onRemove={() => setRemoving(server.name)}
                  onKeep={() => {
                    edit({ removed: draft.removed.filter((name) => name !== server.name) })
                    focusRow(server.name)
                  }}
                />
              ))}
            </ul>
          )}
        </div>
      </Card>

      {removing !== null ? (
        <RemoveDialog
          name={removing}
          signedIn={Boolean(statusOf(removing)?.authenticated)}
          onCancel={() => setRemoving(null)}
          onConfirm={() => {
            const name = removing
            setRemoving(null)
            edit({ removed: [...draft.removed, name] })
            focusRow(name)
          }}
        />
      ) : null}
    </>
  )
}

function without<T>(record: Record<string, T>, name: string): Record<string, T> {
  const next = { ...record }
  delete next[name]
  return next
}

function retryText(retry: McpRetry): string {
  const attempts = retry.attempts ?? 0
  return [
    t(retry.reason === 'exited' ? 'settings.mcp.retry.exited' : 'settings.mcp.retry.boot'),
    attempts === 1
      ? t('settings.mcp.retry.attempts.one')
      : attempts > 1
        ? fill('settings.mcp.retry.attempts', { n: attempts })
        : '',
    retry.nextRetryAt
      ? fill('settings.mcp.retry.next', {
          time: new Date(retry.nextRetryAt * 1000).toLocaleTimeString(),
        })
      : '',
    retry.lastError ? fill('settings.mcp.retry.error', { message: retry.lastError }) : '',
  ]
    .filter(Boolean)
    .join(' ')
}

function ServerRow({
  server,
  status,
  state,
  staged,
  mayAct,
  mayEdit,
  busy,
  error,
  onSwitch,
  onAct,
  onRemove,
  onKeep,
}: {
  server: McpServer
  status: McpStatus | undefined
  state: McpState
  /** The change waiting for Save: the switch's new value, or its removal. */
  staged: boolean | 'remove' | undefined
  mayAct: boolean
  mayEdit: boolean
  busy: Action | undefined
  error: string | undefined
  onSwitch: (on: boolean) => void
  onAct: (action: Action) => void
  onRemove: () => void
  onKeep: () => void
}) {
  const { name } = server
  const removed = staged === 'remove'
  const on = typeof staged === 'boolean' ? staged : isEnabled(server)
  const target = serverTarget(server)
  const tools = toolRows(status)
  const actOff = !mayAct || staged !== undefined || busy !== undefined
  const Icon = server.transport === 'stdio' ? Terminal : Server
  const meta = [
    target?.args === 1
      ? t('settings.mcp.args.one')
      : target && target.args > 1
        ? fill('settings.mcp.args', { n: target.args })
        : '',
    tools.length === 1
      ? t('settings.mcp.tools.one')
      : tools.length > 1
        ? fill('settings.mcp.tools', { n: tools.length })
        : '',
    server.oauth && status
      ? t(status.authenticated ? 'settings.mcp.signedIn' : 'settings.mcp.signedOut')
      : '',
  ].filter(Boolean)
  const help =
    staged === undefined
      ? state === 'retrying' && status?.retry
        ? retryText(status.retry)
        : STATE_HELP[state]
          ? t(STATE_HELP[state])
          : ''
      : [
          t(
            removed
              ? 'settings.mcp.unsaved.remove'
              : staged
                ? 'settings.mcp.unsaved.enable'
                : 'settings.mcp.unsaved.disable',
          ),
          staged === true && server.transport === 'stdio' ? t('settings.mcp.enable.stdio') : '',
        ]
          .filter(Boolean)
          .join(' ')

  return (
    <li
      className="agt-row mcp-row"
      data-server={name}
      data-off={on ? undefined : 'true'}
      data-removed={removed ? 'true' : undefined}
    >
      <span className="agt-glyph" data-owner={state === 'connected' ? 'custom' : 'builtin'}>
        <Icon strokeWidth={1.75} aria-hidden />
      </span>
      <div className="agt-row__text">
        <div className="agt-row__title">
          <span className="agt-row__name">{name}</span>
          <Pill tone={TONE[state]}>{t(`settings.mcp.state.${state}`)}</Pill>
          {staged !== undefined ? (
            <span className="mac-chip">{t('settings.mcp.unsaved')}</span>
          ) : null}
        </div>
        <div className="agt-row__meta">
          <code>{target ? target.text : t('settings.mcp.incomplete')}</code>
          <span>{transportLabel(server.transport)}</span>
          {meta.map((part) => (
            <span key={part}>{part}</span>
          ))}
        </div>
        {help ? <p className="mcp-row__help">{help}</p> : null}
        {error ? (
          <p className="stg-error" role="alert">
            {error}
          </p>
        ) : null}
        {tools.length > 0 ? (
          <details className="stg-details">
            <summary className="stg-details__summary">
              <ChevronRight className="size-3.5" strokeWidth={2} aria-hidden />
              <span>{t('settings.mcp.tools.show')}</span>
            </summary>
            <ul className="mcp-tools" aria-label={fill('settings.mcp.tools.list', { name })}>
              {tools.map((tool) => (
                <li key={tool.name}>
                  <code>{tool.name}</code>
                  {tool.original ? (
                    <span>{fill('settings.mcp.tools.original', { name: tool.original })}</span>
                  ) : null}
                </li>
              ))}
            </ul>
          </details>
        ) : null}
      </div>
      <div className="agt-row__actions">
        {removed ? (
          <Button
            disabled={!mayEdit}
            aria-label={fill('settings.mcp.undo.label', { name })}
            onClick={onKeep}
          >
            {t('settings.mcp.undo')}
          </Button>
        ) : (
          <>
            {state === 'connected' ? (
              <Button
                disabled={actOff}
                aria-label={fill('settings.mcp.disconnect.label', { name })}
                onClick={() => onAct('disconnect')}
              >
                {t(
                  busy === 'disconnect' ? 'settings.mcp.disconnecting' : 'settings.mcp.disconnect',
                )}
              </Button>
            ) : state === 'signIn' ? (
              <Button
                aria-label={fill('settings.mcp.signIn.label', { name })}
                onClick={openConsole}
              >
                {t('settings.mcp.signIn')}
              </Button>
            ) : state === 'disconnected' || state === 'retrying' ? (
              <Button
                disabled={actOff}
                aria-label={fill('settings.mcp.connect.label', { name })}
                onClick={() => onAct('connect')}
              >
                {t(busy === 'connect' ? 'settings.mcp.connecting' : 'settings.mcp.connect')}
              </Button>
            ) : null}
            <Switch
              checked={on}
              disabled={!mayEdit}
              aria-label={fill('settings.mcp.enable.label', { name })}
              onCheckedChange={onSwitch}
            />
            <Button
              variant="ghost"
              size="icon"
              disabled={!mayEdit}
              aria-label={fill('settings.mcp.remove.label', { name })}
              title={fill('settings.mcp.remove.label', { name })}
              onClick={onRemove}
            >
              <Trash2 className="size-3.5" strokeWidth={2} aria-hidden />
            </Button>
          </>
        )}
      </div>
    </li>
  )
}

function RemoveDialog({
  name,
  signedIn,
  onCancel,
  onConfirm,
}: {
  name: string
  signedIn: boolean
  onCancel: () => void
  onConfirm: () => void
}) {
  const titleId = useId()
  const bodyId = useId()
  return (
    <ModalShell
      role="alertdialog"
      labelledBy={titleId}
      describedBy={bodyId}
      onClose={onCancel}
      overlayClassName="stg-confirm__overlay"
      className="stg-confirm"
    >
      <h2 id={titleId}>{fill('settings.mcp.confirm.title', { name })}</h2>
      <p id={bodyId}>
        {t('settings.mcp.confirm.body')}
        {signedIn ? ` ${t('settings.mcp.confirm.signedIn')}` : ''}
      </p>
      <div className="stg-confirm__actions">
        <Button onClick={onCancel}>{t('settings.mcp.confirm.cancel')}</Button>
        <Button variant="danger" onClick={onConfirm}>
          {t('settings.mcp.confirm.remove')}
        </Button>
      </div>
    </ModalShell>
  )
}
