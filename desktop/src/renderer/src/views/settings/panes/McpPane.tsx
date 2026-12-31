import '../agents.css'
import '../mcp.css'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ChevronRight,
  ExternalLink,
  LoaderCircle,
  Pencil,
  Plug,
  Plus,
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
import { t as shared } from '@/i18n'
import { createServerDraft, transportLabel } from '@/views/mcp/logic'
import { presetFor } from '@/views/mcp/presets'
import { isMethodNotFoundRpcError, type SettingsSnapshot } from '@/views/settings/snapshot'
import { Button } from '~/components/ui/button'
import { Switch } from '~/components/ui/switch'
import { t, type MessageKey } from '~/i18n'
import { desktopApi } from '~/lib/desktop-api'
import { useGateway } from '~/stores/gateway'
import {
  applyDraft,
  draftPatches,
  draftProblem,
  editFromForm,
  EMPTY_DRAFT,
  followUps,
  hasDuplicateNames,
  isDirty,
  isEnabled,
  pruneDraft,
  renamed,
  savedSettings,
  serverFromForm,
  serverState,
  serverTarget,
  stagedServer,
  toolRows,
  withEdit,
  type McpDraft,
  type McpRetry,
  type McpServer,
  type McpState,
  type McpStatus,
} from '../mcp/logic'
import { McpSheet, type McpForm } from '../mcp/McpSheet'
import { moreOf } from '../mcp/more'
import { useDraft } from '../memory/drafts'
import { cancelSignIn, settleSignIns, startSignIn, useSignIns, type SignIn } from '../mcp/sign-in'
import { Card, Empty, Head, Notice, Pill, Row, type Tone } from '../parts'
import { PendingRestartNotice } from '../PendingRestartNotice'
import { SNAPSHOT_KEY, useConfigSnapshot, withRevision } from '../use-snapshot'
import { keepFocus, useArrivalFocus } from './focus'

type Action = 'connect' | 'disconnect' | 'signIn' | 'signOut'

/** How often the state is read while a sign-in waits for the browser. */
const SIGN_IN_POLL_MS = 3_000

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

const SIGN_IN_FAILED: Record<string, MessageKey> & { failed: MessageKey } = {
  refused: 'settings.mcp.signIn.refused',
  expired: 'settings.mcp.signIn.expired',
  failed: 'settings.mcp.signIn.failed',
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

/** Where the gateway's configuration mounts its web console. */
function consolePath(snapshot: SettingsSnapshot): unknown {
  const config = snapshot.config as { control_ui?: { base_path?: unknown } } | undefined
  return config?.control_ui?.base_path
}

function openConsole() {
  const url = gatewayNow()
  if (url) void desktopApi().app.openExternal(url)
}

/**
 * Settings › MCP: the servers the gateway connects to. The runtime switch, a
 * server's own switch and Remove are configuration and wait for Save; Connect
 * and Disconnect act on the running gateway at once and last until it stops.
 * So do Sign in, which goes on in the system browser, and Sign out.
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
  const [form, setForm] = useState<McpForm | null>(null)
  const waits = useSignIns((s) => s.waits[url])
  const waiting = Object.keys(waits ?? {}).length > 0

  /** End the sign-ins that the gateway's answer, or the clock, says are over. */
  function settle(res: StatusResponse | null, asked: typeof waits) {
    if (gatewayNow() !== url) return
    const over = settleSignIns(url, (name) => res?.servers?.find((s) => s.name === name), asked)
    for (const name of over.done) {
      toast.success(fill('settings.mcp.toast.signedIn', { name }))
    }
    for (const [name, reason] of Object.entries(over.failed)) {
      setErrors((all) => ({ ...all, [name]: t(SIGN_IN_FAILED[reason] ?? SIGN_IN_FAILED.failed) }))
    }
  }

  const status = useQuery<StatusResponse>({
    queryKey: ['settings', 'mcp', 'status', url],
    enabled: connected,
    retry: false,
    refetchOnWindowFocus: false,
    refetchInterval: waiting ? SIGN_IN_POLL_MS : false,
    // The browser is in front then.
    refetchIntervalInBackground: true,
    queryFn: async () => {
      let res: StatusResponse | null = null
      const asked = useSignIns.getState().waits[url]
      try {
        res = await rpc.call<StatusResponse | null>('mcp.status')
      } finally {
        // On a failure too: the wait has an end either way.
        settle(res, asked)
      }
      return res ?? {}
    },
  })
  const refetchStatus = status.refetch
  const statusKnown = status.isSuccess
  const statusOf = (name: string) => status.data?.servers?.find((s) => s.name === name)

  const dirty = isDirty(draft)
  const refresh = useCallback(
    () => Promise.all([reload(), refetchStatus()]),
    [reload, refetchStatus],
  )

  // Back from the browser, where a server was signed in to, or added in the console.
  useEffect(() => {
    const onFocus = () => {
      if (useConnection.getState().state !== 'connected') return
      void refresh()
    }
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [refresh])

  function edit(change: Partial<McpDraft>, readOn = snapshot.revision ?? null) {
    save.reset()
    setDraft(pruneDraft(saved, { ...draft, ...change, revision: draft.revision ?? readOn }))
  }

  /** Stage what the form holds; its revision is the one it was opened on. */
  function applyForm({ draft: filled, more, target, revision }: McpForm) {
    setForm(null)
    if (target?.kind === 'saved') {
      const { name } = target
      const change = withEdit(draft.edits[name] ?? {}, editFromForm(filled, more))
      edit({ edits: { ...draft.edits, [name]: change } }, revision)
      return
    }
    const server = serverFromForm(filled, more)
    const added = target
      ? draft.added.map((s, i) => (i === target.index ? server : s))
      : [...draft.added, server]
    edit({ added }, revision)
  }

  /** Back on a server's row once the control that held focus is gone or greyed out. */
  function focusRow(name: string) {
    keepFocus(listRef.current, () => {
      const rows = listRef.current?.querySelectorAll<HTMLElement>('[data-server]') ?? []
      const row = Array.from(rows).find((el) => el.dataset.server === name)
      return row?.querySelector<HTMLElement>('button:not(:disabled)')
    })
  }

  /** Do it on the running gateway now. *asked*: by a button, so it says how it went. */
  async function act(
    name: string,
    action: Action,
    { asked, forgetUrl }: { asked: boolean; forgetUrl?: string },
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
      } else if (action === 'signIn') {
        const result = await startSignIn(rpc, url, name, consolePath(snapshot))
        if (result === 'connected') toast.success(fill('settings.mcp.toast.connected', { name }))
      } else if (action === 'signOut') {
        await rpc.call('mcp.oauth.clear', { name })
        toast.success(fill('settings.mcp.toast.signedOut', { name }))
      } else {
        const disconnect = () => rpc.call('mcp.disconnect', { name })
        // Removed, renamed or at another URL: its saved sign-in goes too, which
        // disconnects as well. The gateway no longer has the entry to look the URL
        // up in; an older one refuses it.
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

  /** Stop waiting for the browser, and let the server's row be used again. */
  async function cancel(name: string) {
    await cancelSignIn(rpc, url, name)
    if (gatewayNow() !== url) return
    await refetchStatus()
    focusRow(name)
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
      // An edited one lets go of its old connection before it opens the new one.
      void Promise.all(
        plan.disconnect.map((name) =>
          act(name, 'disconnect', { asked: false, forgetUrl: plan.forget[name] }),
        ),
      ).then(() => {
        if (gatewayNow() !== gateway) return
        for (const name of plan.connect) void act(name, 'connect', { asked: false })
      })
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
  const problem = saving ? null : draftProblem(saved, draft)
  const renames = renamed(draft)
  const refreshing = status.isFetching

  function openForm(server?: McpServer, name?: string) {
    setForm({
      draft: createServerDraft(server && { ...server, originalName: server.name }),
      more: moreOf(server ?? {}),
      target: name === undefined ? null : { kind: 'saved', name },
      revision: snapshot.revision ?? null,
    })
  }
  const addButton = (
    <Button variant="primary" disabled={locked || duplicates} onClick={() => openForm()}>
      <Plus className="size-3.5" strokeWidth={2} aria-hidden />
      {t('settings.mcp.add')}
    </Button>
  )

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
      {problem ? <Notice tone="danger">{t(`settings.mcp.problem.${problem}`)}</Notice> : null}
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
          <div className="mcp-head">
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
            {addButton}
          </div>
        }
        footNote={
          save.isError ? (
            <span className="stg-error" role="alert">
              {`${t('settings.saveFailed')}: ${errorText(save.error)}`}
            </span>
          ) : renames.length > 0 ? (
            t('settings.mcp.saveNote.renamed')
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
                disabled={locked || conflict || problem !== null}
                onClick={() => save.mutate({ patches: draftPatches(saved, draft) })}
              >
                {saving ? t('settings.mcp.saving') : t('settings.save')}
              </Button>
            </>
          ) : undefined
        }
      >
        <div ref={listRef}>
          {saved.servers.length === 0 && draft.added.length === 0 ? (
            <Empty
              icon={<Plug strokeWidth={1.75} />}
              title={t('settings.mcp.empty.title')}
              body={t('settings.mcp.empty.body')}
              action={addButton}
            />
          ) : (
            <ul className="agt-list" aria-label={t('settings.mcp.servers')}>
              {saved.servers.map((server, index) => (
                <ServerRow
                  key={duplicates ? `${index}:${server.name}` : server.name}
                  id={server.name}
                  server={stagedServer(server, draft)}
                  status={statusOf(server.name)}
                  state={serverState(server, statusOf(server.name), {
                    runtimeOn: saved.enabled,
                    statusKnown,
                  })}
                  staged={{
                    kind: draft.removed.includes(server.name)
                      ? 'remove'
                      : draft.edits[server.name]
                        ? 'edit'
                        : undefined,
                    on: draft.switches[server.name],
                  }}
                  runtimeOn={next.enabled}
                  // Connect works on what is saved, so a pending change comes first.
                  mayAct={connected && !saving && !duplicates && draft.enabled === null}
                  // A sign-in works on what was saved when it began, so it ends first.
                  mayEdit={!locked && !duplicates && !waits?.[server.name]}
                  // One save does not both remove a server and rename another.
                  mayRemove={renames.every((name) => name === server.name)}
                  busy={busy[server.name]}
                  signIn={waits?.[server.name]}
                  error={errors[server.name]}
                  onSwitch={(on) => edit({ switches: { ...draft.switches, [server.name]: on } })}
                  onAct={(action) => void act(server.name, action, { asked: true })}
                  onCancel={() => void cancel(server.name)}
                  onEdit={() => openForm(stagedServer(server, draft), server.name)}
                  onRemove={() => setRemoving(server.name)}
                  onKeep={() => {
                    edit({ removed: draft.removed.filter((name) => name !== server.name) })
                    focusRow(server.name)
                  }}
                />
              ))}
              {draft.added.map((server, index) => (
                <ServerRow
                  key={`new:${index}`}
                  id={`new:${index}`}
                  server={server}
                  status={undefined}
                  state="unknown"
                  staged={{ kind: 'add', on: undefined }}
                  runtimeOn={next.enabled}
                  mayAct={false}
                  mayEdit={!locked}
                  mayRemove
                  busy={undefined}
                  signIn={undefined}
                  error={undefined}
                  onSwitch={(enabled) =>
                    edit({
                      added: draft.added.map((s, i) => (i === index ? { ...s, enabled } : s)),
                    })
                  }
                  onAct={() => {}}
                  onCancel={() => {}}
                  onEdit={() =>
                    setForm({
                      draft: createServerDraft({ ...server, originalName: server.name }),
                      more: moreOf(server),
                      target: { kind: 'added', index },
                      revision: snapshot.revision ?? null,
                    })
                  }
                  onRemove={() => {
                    edit({ added: draft.added.filter((_, i) => i !== index) })
                    keepFocus(listRef.current)
                  }}
                  onKeep={() => {}}
                />
              ))}
            </ul>
          )}
        </div>
      </Card>

      {form ? (
        <McpSheet
          form={form}
          saved={saved}
          staged={draft}
          toolNames={(name) => toolRows(statusOf(name)).map((tool) => tool.original || tool.name)}
          onClose={() => setForm(null)}
          onApply={applyForm}
        />
      ) : null}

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

/** What the change waiting for Save does to this server. */
function stagedText(server: McpServer, staged: Staged, runtimeOn: boolean): string {
  const { kind, on } = staged
  if (kind === 'remove') return t('settings.mcp.unsaved.remove')
  const connects = isEnabled(server) && runtimeOn
  return [
    kind ? t(`settings.mcp.unsaved.${kind}`) : '',
    on === undefined ? '' : t(`settings.mcp.unsaved.${on ? 'enable' : 'disable'}`),
    kind === 'add' && !runtimeOn ? t('settings.mcp.unsaved.paused') : '',
    connects && server.transport === 'stdio' ? t('settings.mcp.enable.stdio') : '',
  ]
    .filter(Boolean)
    .join(' ')
}

/** Where a sign-in that waits for the browser is. */
function signInText(signIn: SignIn, signedIn: boolean): string {
  if (signedIn) return t('settings.mcp.signIn.connecting')
  return [t('settings.mcp.signIn.waiting'), signIn.asksToken ? t('settings.mcp.signIn.token') : '']
    .filter(Boolean)
    .join(' ')
}

interface Staged {
  kind: 'add' | 'edit' | 'remove' | undefined
  /** The switch's new value, where it changed. */
  on: boolean | undefined
}

function ServerRow({
  id,
  server,
  status,
  state,
  staged,
  runtimeOn,
  mayAct,
  mayEdit,
  mayRemove,
  busy,
  signIn,
  error,
  onSwitch,
  onAct,
  onCancel,
  onEdit,
  onRemove,
  onKeep,
}: {
  /** The name it is saved under, which a staged new name does not change. */
  id: string
  /** As it will be saved. */
  server: McpServer
  status: McpStatus | undefined
  state: McpState
  staged: Staged
  /** The switch for all servers, as it will be saved. */
  runtimeOn: boolean
  mayAct: boolean
  mayEdit: boolean
  mayRemove: boolean
  busy: Action | undefined
  /** Set while a sign-in waits for the browser. */
  signIn: SignIn | undefined
  error: string | undefined
  onSwitch: (on: boolean) => void
  onAct: (action: Action) => void
  /** Stop the sign-in that waits. */
  onCancel: () => void
  onEdit: () => void
  onRemove: () => void
  onKeep: () => void
}) {
  const { name } = server
  const removed = staged.kind === 'remove'
  const added = staged.kind === 'add'
  const changed = staged.kind !== undefined || staged.on !== undefined
  const on = isEnabled(server)
  const target = serverTarget(server)
  const tools = toolRows(status)
  const actOff = !mayAct || changed || busy !== undefined || signIn !== undefined
  const riskKey = state === 'connected' ? undefined : presetFor(server)?.riskKey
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
  const help = changed
    ? stagedText(server, staged, runtimeOn)
    : signIn
      ? signInText(signIn, Boolean(status?.authenticated))
      : state === 'retrying' && status?.retry
        ? retryText(status.retry)
        : STATE_HELP[state]
          ? t(STATE_HELP[state])
          : ''

  return (
    <li
      className="agt-row mcp-row"
      data-server={id}
      data-off={on ? undefined : 'true'}
      data-removed={removed ? 'true' : undefined}
    >
      <span className="agt-glyph" data-owner={state === 'connected' ? 'custom' : 'builtin'}>
        <Icon strokeWidth={1.75} aria-hidden />
      </span>
      <div className="agt-row__text">
        <div className="agt-row__title">
          <span className="agt-row__name">{name}</span>
          {added ? null : <Pill tone={TONE[state]}>{t(`settings.mcp.state.${state}`)}</Pill>}
          {changed ? <span className="mac-chip">{t('settings.mcp.unsaved')}</span> : null}
        </div>
        <div className="agt-row__meta">
          <code>{target ? target.text : t('settings.mcp.incomplete')}</code>
          <span>{transportLabel(server.transport)}</span>
          {meta.map((part) => (
            <span key={part}>{part}</span>
          ))}
        </div>
        {help ? <p className="mcp-row__help">{help}</p> : null}
        {riskKey && !removed ? <p className="mcp-row__help">{shared(riskKey)}</p> : null}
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
            ) : state === 'signIn' && signIn ? (
              <Button
                aria-label={fill('settings.mcp.signIn.cancel.label', { name })}
                onClick={onCancel}
              >
                {t('settings.mcp.signIn.cancel')}
              </Button>
            ) : state === 'signIn' ? (
              <Button
                disabled={actOff}
                aria-label={fill('settings.mcp.signIn.label', { name })}
                onClick={() => onAct('signIn')}
              >
                {t(busy === 'signIn' ? 'settings.mcp.signIn.starting' : 'settings.mcp.signIn')}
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
            {server.oauth && status?.authenticated && !added ? (
              <Button
                disabled={actOff}
                aria-label={fill('settings.mcp.signOut.label', { name })}
                onClick={() => onAct('signOut')}
              >
                {t(busy === 'signOut' ? 'settings.mcp.signingOut' : 'settings.mcp.signOut')}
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
              aria-label={fill('settings.mcp.edit.label', { name })}
              title={fill('settings.mcp.edit.label', { name })}
              onClick={onEdit}
            >
              <Pencil className="size-3.5" strokeWidth={2} aria-hidden />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              disabled={!mayEdit || !mayRemove}
              aria-label={fill('settings.mcp.remove.label', { name })}
              title={
                mayRemove
                  ? fill('settings.mcp.remove.label', { name })
                  : t('settings.mcp.saveNote.renamed')
              }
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
