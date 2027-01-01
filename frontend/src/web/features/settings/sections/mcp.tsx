import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  CheckCircle2,
  ExternalLink,
  Eye,
  EyeOff,
  KeyRound,
  Link2,
  Loader2,
  LogOut,
  Pencil,
  Plug,
  Plus,
  RefreshCw,
  Server,
  Terminal,
  Trash2,
  TriangleAlert,
  Unplug,
  Wrench,
  XCircle,
} from 'lucide-react'
import { useId, useState } from 'react'
import { useLocation } from 'react-router'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webCommon'
import '@/i18n/en/webSetCapabilities'
import { controlPath } from '@/lib/control-base'
import {
  blockedBecause,
  gate,
  requireConnection,
  type Gate,
  type GateBlock,
} from '@/lib/disabled-reason'
import { cn } from '@/lib/utils'
import { configValueAt } from '@/views/config/logic'
import {
  createServerDraft,
  serverDetail,
  serverFromDraft,
  serverPresentation,
  transportLabel,
  validateServerDraft,
  type McpDraftErrors,
  type McpServerConfig,
  type McpServerDraft,
  type McpServerStatus,
  type McpServerTone,
  type McpStatusResponse,
  type McpTransport,
} from '@/views/mcp/logic'
import { MCP_PRESETS, presetDraft, presetFor, type McpPreset } from '@/views/mcp/presets'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/web/components/ui/alert-dialog'
import { Badge, StatusDot } from '@/web/components/ui/badge'
import { Button } from '@/web/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/web/components/ui/dialog'
import { Input, Select, Textarea } from '@/web/components/ui/input'
import { SectionHeader } from '@/web/components/ui/section-header'
import { EmptyState, ErrorState, LoadingRegion, Skeleton } from '@/web/components/ui/states'
import { Row, Rows } from '@/web/motion/Rows'
import { Switch } from '@/web/components/ui/switch'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import { useConfigEditor, useConfigSnapshot, type ConfigEditor } from '../config-editor'
import { ConfigField, useRegisterFields, useReveal } from '../fields'
import { SaveBar } from '../SaveBar'
import type { McpOAuthOutcome } from '../McpOAuthCallback'
import { Notice } from '../ui'

// Settings › MCP (control-ui-settings "MCP"). The runtime switch and the server
// list are configuration (`mcp.enabled`, `mcp.servers`) and go through the
// explicit-save editor; connecting, disconnecting and OAuth act on the running
// gateway immediately. OAuth returns through `/mcp/oauth/callback`, which hands
// its outcome back here in navigation state.

/** The browser hop to an authorization server; a seam so tests can observe it. */
export const oauthRedirect = {
  assign(url: string): void {
    window.location.assign(url)
  },
}

interface ConnectResponse {
  connected?: boolean
  authorizationRequired?: boolean
  authorizationUrl?: string
}

const STATUS_KEY = ['mcp', 'status'] as const

type BadgeTone = 'ok' | 'warn' | 'neutral' | 'danger' | 'accent'

const TONE_BADGE: Record<McpServerTone, BadgeTone> = {
  connected: 'ok',
  authorization: 'warn',
  paused: 'neutral',
  offline: 'neutral',
  unavailable: 'danger',
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function asServers(value: unknown): McpServerConfig[] {
  return Array.isArray(value) ? (value as McpServerConfig[]) : []
}

function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b)
}

function useMcpStatus() {
  const rpc = useRpc()
  return useQuery({
    queryKey: STATUS_KEY,
    retry: false,
    queryFn: async () => {
      await rpc.waitForConnection()
      return (await rpc.call<McpStatusResponse>('mcp.status')) ?? {}
    },
  })
}

/**
 * The section's editor, with the follow-up a saved server list needs: forget
 * the OAuth tokens of servers that were removed, renamed or given another URL,
 * disconnect everything when the runtime is paused, and connect the servers
 * that were added or changed.
 */
function useMcpEditor(): ConfigEditor {
  const editor = useConfigEditor()
  const rpc = useRpc()
  const queryClient = useQueryClient()

  const sync = async (saved: () => Promise<boolean>) => {
    const before = asServers(configValueAt(editor.config, 'mcp.servers'))
    const after = asServers(editor.value('mcp.servers'))
    const enabled = Boolean(editor.value('mcp.enabled'))
    if (!(await saved())) return false
    const settle = (calls: Promise<unknown>[]) => Promise.allSettled(calls)
    await settle(
      before
        .filter((s) => !after.some((a) => a.name === s.name && (a.url ?? '') === (s.url ?? '')))
        .map((s) => {
          const disconnect = () => rpc.call('mcp.disconnect', { name: s.name })
          // Tokens are kept by name and URL, and the gateway no longer has this entry.
          return s.url
            ? rpc.call('mcp.oauth.clear', { name: s.name, url: s.url }).catch(disconnect)
            : disconnect()
        }),
    )
    if (!enabled) {
      await settle(after.map((s) => rpc.call('mcp.disconnect', { name: s.name })))
    } else {
      const changed = after.filter(
        (s) =>
          !same(
            s,
            before.find((b) => b.name === s.name),
          ),
      )
      await settle(changed.map((s) => rpc.call('mcp.connect', { name: s.name })))
    }
    await queryClient.invalidateQueries({ queryKey: STATUS_KEY })
    return true
  }
  return {
    ...editor,
    save: () => sync(editor.save),
    overwrite: () => sync(editor.overwrite),
  }
}

export function McpSection() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const editor = useMcpEditor()
  const snapshot = useConfigSnapshot()
  const status = useMcpStatus()
  const connection = useDisplayedConnection()
  const offline = requireConnection(connection)
  const online = gate(offline)
  const reasonId = useId()
  const location = useLocation()
  const outcome = (location.state as Partial<McpOAuthOutcome> | null)?.mcpOAuth
  const [outcomeDismissed, setOutcomeDismissed] = useState(false)

  const [draft, setDraft] = useState<McpServerDraft | null>(null)
  const [adding, setAdding] = useState(false)
  const [removing, setRemoving] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [rowErrors, setRowErrors] = useState<Record<string, string>>({})

  useRegisterFields('mcp', [
    { id: 'mcp.enabled', label: t('webSetCapabilities.mcpRuntime') },
    { id: 'mcp-servers', label: t('webSetCapabilities.mcpServers') },
  ])

  const enabled = Boolean(editor.value('mcp.enabled'))
  const servers = asServers(editor.value('mcp.servers'))
  const saved = asServers(configValueAt(editor.config, 'mcp.servers'))
  const statusByName: Record<string, McpServerStatus> = Object.fromEntries(
    (status.data?.servers ?? []).map((s) => [s.name, s]),
  )
  const statusAvailable = !status.isError
  const connected = Object.values(statusByName).filter((s) => s.connected).length
  const tools = Object.values(statusByName).reduce((n, s) => n + (s.tools?.length ?? 0), 0)
  const savedEnabled = Boolean(configValueAt(editor.config, 'mcp.enabled'))

  const refresh = () => queryClient.invalidateQueries({ queryKey: STATUS_KEY })

  /** Run a row action, keeping its failure next to the row. */
  const act = async (name: string, kind: string, work: () => Promise<void>) => {
    setBusy(`${kind}:${name}`)
    setRowErrors((prev) => {
      const next = { ...prev }
      delete next[name]
      return next
    })
    try {
      await work()
    } catch (error) {
      setRowErrors((prev) => ({ ...prev, [name]: errorMessage(error) }))
    } finally {
      setBusy(null)
      void refresh()
    }
  }

  const startOAuth = async (name: string) => {
    const result = await rpc.call<ConnectResponse>('mcp.oauth.start', {
      name,
      redirectUri: `${window.location.origin}${controlPath('/mcp/oauth/callback')}`,
    })
    if (result?.connected) {
      toast.success(t('webSetCapabilities.mcpConnected', { name }))
      return
    }
    if (!result?.authorizationUrl) throw new Error(t('webSetCapabilities.mcpNoAuthUrl'))
    oauthRedirect.assign(result.authorizationUrl)
  }

  const connect = (name: string) =>
    act(name, 'connect', async () => {
      const result = await rpc.call<ConnectResponse>('mcp.connect', { name })
      if (result?.authorizationRequired) await startOAuth(name)
      else toast.success(t('webSetCapabilities.mcpConnected', { name }))
    })

  const authorize = (name: string) => act(name, 'connect', () => startOAuth(name))

  const disconnect = (name: string) =>
    act(name, 'disconnect', async () => {
      await rpc.call('mcp.disconnect', { name })
      toast.success(t('webSetCapabilities.mcpDisconnected', { name }))
    })

  const signOut = (name: string) =>
    act(name, 'signout', async () => {
      await rpc.call('mcp.oauth.clear', { name })
      toast.success(t('webSetCapabilities.mcpSignedOut', { name }))
    })

  const stageServer = (server: McpServerConfig, originalName: string | null) => {
    const next = [...servers]
    const index = next.findIndex((s) => s.name === originalName)
    if (index >= 0) next[index] = server
    else next.push(server)
    editor.set('mcp.servers', next)
    setDraft(null)
  }

  const openAdd = () => {
    setAdding(true)
    setDraft(createServerDraft())
  }
  const openEdit = (server: McpServerConfig) => {
    setAdding(false)
    setDraft(createServerDraft({ ...server, originalName: server.name }))
  }

  if (snapshot.isError) {
    return (
      <ErrorState
        title={t('webSetCapabilities.mcpLoadFailed')}
        message={errorMessage(snapshot.error)}
        onRetry={() => void snapshot.refetch()}
      />
    )
  }
  if (!editor.ready) {
    return (
      <LoadingRegion className="flex flex-col gap-4">
        <Skeleton className="h-28 rounded-card" />
        <Skeleton className="h-32 rounded-card" />
      </LoadingRegion>
    )
  }

  const dash = t('webSetCapabilities.dash')
  const summary = [
    [t('webSetCapabilities.mcpTileConfigured'), saved.length],
    [t('webSetCapabilities.mcpTileConnected'), statusAvailable ? connected : dash],
    [t('webSetCapabilities.mcpTileTools'), statusAvailable ? tools : dash],
    [
      t('webSetCapabilities.mcpTileRuntime'),
      !statusAvailable
        ? t('webSetCapabilities.mcpRuntimeUnknown')
        : savedEnabled
          ? t('webSetCapabilities.mcpRuntimeOn')
          : t('webSetCapabilities.mcpRuntimeOff'),
    ],
  ] as const

  return (
    <div className="flex flex-col gap-4">
      {outcome && !outcomeDismissed ? (
        <Notice
          role={outcome.ok ? 'status' : 'alert'}
          tone={outcome.ok ? 'ok' : 'danger'}
          className="anim-fade-in"
          icon={outcome.ok ? <CheckCircle2 data-status-icon /> : <XCircle data-status-icon />}
          actions={
            <Button size="sm" variant="ghost" onClick={() => setOutcomeDismissed(true)}>
              {t('webSetCapabilities.dismiss')}
            </Button>
          }
        >
          {outcome.ok
            ? t('webSetCapabilities.mcpOAuthDone')
            : t('webSetCapabilities.mcpOAuthError', { message: outcome.message })}
        </Notice>
      ) : null}

      {online.reason ? (
        <Notice id={reasonId} role="status" tone="warn" className="text-small">
          {online.reason}
        </Notice>
      ) : null}

      <div className="set-card py-1">
        <ConfigField
          editor={editor}
          path="mcp.enabled"
          label={t('webSetCapabilities.mcpRuntime')}
          help={t('webSetCapabilities.mcpRuntimeHelp')}
          type={{ kind: 'boolean' }}
        />
        <dl className="flex flex-wrap gap-x-5 gap-y-1 border-t border-border py-2.5 text-small">
          {summary.map(([label, value]) => (
            <div key={label} className="flex gap-1.5">
              <dt className="text-text-muted">{label}</dt>
              <dd className="font-medium tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
      </div>

      {status.isError ? (
        <ErrorState
          title={t('webSetCapabilities.mcpStatusFailed')}
          message={t('webSetCapabilities.mcpStatusFailedBody')}
          onRetry={() => void status.refetch()}
        />
      ) : null}

      <section
        aria-labelledby="mcp-servers-title"
        data-field-id="mcp-servers"
        className="flex flex-col gap-3 pt-2"
      >
        <SectionHeader
          id="mcp-servers-title"
          title={t('webSetCapabilities.mcpServersTitle')}
          actions={
            <>
              <Button size="sm" variant="outline" onClick={() => void refresh()}>
                <RefreshCw aria-hidden className={cn(status.isFetching && 'animate-spin')} />
                {t('webSetCapabilities.refresh')}
              </Button>
              <Button size="sm" variant="outline" onClick={openAdd}>
                <Plus aria-hidden />
                {t('webSetCapabilities.mcpAdd')}
              </Button>
            </>
          }
        />

        {servers.length === 0 ? (
          <EmptyState
            icon={<Plug />}
            title={t('webSetCapabilities.mcpEmpty')}
            description={t('webSetCapabilities.mcpEmptyBody')}
            action={
              <Button size="sm" variant="primary" onClick={openAdd}>
                <Plus aria-hidden />
                {t('webSetCapabilities.mcpAdd')}
              </Button>
            }
            className="set-card border-dashed py-10 shadow-none"
          />
        ) : (
          <ul role="list" className="set-list">
            <Rows>
              {servers.map((server) => (
                <Row key={server.name}>
                  <ServerRow
                    server={server}
                    status={statusByName[server.name]}
                    runtimeOn={savedEnabled}
                    statusAvailable={statusAvailable}
                    unsaved={
                      !same(
                        server,
                        saved.find((s) => s.name === server.name),
                      )
                    }
                    online={online}
                    offline={offline}
                    reasonId={reasonId}
                    busy={busy}
                    error={rowErrors[server.name]}
                    onConnect={() => void connect(server.name)}
                    onAuthorize={() => void authorize(server.name)}
                    onDisconnect={() => void disconnect(server.name)}
                    onSignOut={() => void signOut(server.name)}
                    onEdit={() => openEdit(server)}
                    onRemove={() => setRemoving(server.name)}
                  />
                </Row>
              ))}
            </Rows>
          </ul>
        )}
        {!same(enabled, savedEnabled) || !same(servers, saved) ? (
          <p className="flex items-center gap-2 text-small text-text-muted">
            <StatusDot tone="accent" className="size-1.5" />
            {t('webSetCapabilities.mcpApplyOnSave')}
          </p>
        ) : null}
      </section>

      <ServerDialog
        draft={draft}
        adding={adding}
        servers={servers}
        onChange={setDraft}
        onClose={() => setDraft(null)}
        onSave={stageServer}
      />

      <AlertDialog
        open={removing !== null}
        onOpenChange={(next) => (next ? undefined : setRemoving(null))}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t('webSetCapabilities.mcpRemoveTitle', { name: String(removing) })}
            </AlertDialogTitle>
            <AlertDialogDescription>{t('webSetCapabilities.mcpRemoveBody')}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('webCommon.cancel')}</AlertDialogCancel>
            <AlertDialogAction
              destructive
              onClick={() =>
                editor.set(
                  'mcp.servers',
                  servers.filter((s) => s.name !== removing),
                )
              }
            >
              {t('webSetCapabilities.mcpRemove')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <SaveBar editor={editor} />
    </div>
  )
}

function ServerRow({
  server,
  status,
  runtimeOn,
  statusAvailable,
  unsaved,
  online,
  offline,
  reasonId,
  busy,
  error,
  onConnect,
  onAuthorize,
  onDisconnect,
  onSignOut,
  onEdit,
  onRemove,
}: {
  server: McpServerConfig
  status?: McpServerStatus
  runtimeOn: boolean
  statusAvailable: boolean
  unsaved: boolean
  online: Gate
  offline: GateBlock | null
  reasonId: string
  busy: string | null
  error?: string
  onConnect: () => void
  onAuthorize: () => void
  onDisconnect: () => void
  onSignOut: () => void
  onEdit: () => void
  onRemove: () => void
}) {
  const state = serverPresentation(server, status, runtimeOn, statusAvailable)
  const needsAuth = server.oauth && !status?.authenticated
  // Connecting acts on the saved configuration, so an unsaved edit blocks it.
  const run = gate(offline, unsaved && blockedBecause(t('webSetCapabilities.mcpSaveFirst')))
  const rowReasonId = `${reasonId}-${server.name}`
  const riskKey = status?.connected ? undefined : presetFor(server)?.riskKey
  const riskId = `${rowReasonId}-risk`
  const describedBy =
    [riskKey ? riskId : '', run.reason ? (online.disabled ? reasonId : rowReasonId) : '']
      .filter(Boolean)
      .join(' ') || undefined
  const rowBusy = busy?.endsWith(`:${server.name}`) ?? false

  return (
    <div className="flex flex-col gap-2 px-4 py-3.5 transition-colors duration-[var(--duration-fast)] hover:bg-surface-2/50">
      <div className="flex flex-wrap items-start gap-3">
        <span
          className={cn(
            'relative grid size-9 shrink-0 place-items-center rounded-control bg-surface-2 text-text-muted shadow-highlight',
            state.tone === 'connected' && 'text-ok',
          )}
          aria-hidden
        >
          {server.transport === 'stdio' ? (
            <Terminal className="size-4" />
          ) : (
            <Server className="size-4" />
          )}
          {state.tone === 'connected' ? (
            <StatusDot
              tone="ok"
              live
              className="absolute -top-0.5 -right-0.5 size-2.5 ring-2 ring-surface-1"
            />
          ) : null}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{server.name}</span>
            <Badge title={state.detail} tone={TONE_BADGE[state.tone]} dot live={rowBusy}>
              {state.label}
            </Badge>
            {unsaved ? (
              <Badge tone="warn" variant="outline">
                {t('webSetCapabilities.mcpUnsaved')}
              </Badge>
            ) : null}
          </div>
          <p className="mt-1 flex flex-wrap items-center gap-1.5 text-small text-text-muted">
            <span className="set-key">{transportLabel(server.transport)}</span>
            {server.oauth ? (
              <span className="inline-flex items-center gap-1">
                <KeyRound className="size-3.5" aria-hidden />
                {t('webSetCapabilities.mcpOAuth')}
              </span>
            ) : null}
            {state.toolCount ? (
              <span className="inline-flex items-center gap-1 tabular-nums">
                <Wrench className="size-3.5" aria-hidden />
                {tPlural('webSetCapabilities.mcpTools', state.toolCount)}
              </span>
            ) : null}
          </p>
          <code
            className="mt-1 block truncate font-mono text-small text-text-muted"
            title={serverDetail(server)}
          >
            {serverDetail(server)}
          </code>
        </div>
        <div className="flex flex-wrap items-center gap-1">
          {statusAvailable && runtimeOn && !status?.connected ? (
            <Button
              size="sm"
              variant="primary"
              disabled={run.disabled || rowBusy}
              aria-describedby={describedBy}
              onClick={needsAuth ? onAuthorize : onConnect}
            >
              {rowBusy ? (
                <Loader2 aria-hidden className="animate-spin" />
              ) : needsAuth ? (
                <KeyRound aria-hidden />
              ) : (
                <Link2 aria-hidden />
              )}
              {rowBusy
                ? t('webSetCapabilities.mcpConnecting')
                : needsAuth
                  ? t('webSetCapabilities.mcpAuthorize')
                  : t('webSetCapabilities.mcpConnect')}
            </Button>
          ) : null}
          {status?.connected ? (
            <Button
              size="sm"
              variant="outline"
              disabled={online.disabled || rowBusy}
              aria-describedby={online.reason ? reasonId : undefined}
              onClick={onDisconnect}
            >
              <Unplug aria-hidden />
              {t('webSetCapabilities.mcpDisconnect')}
            </Button>
          ) : null}
          {server.oauth && status?.authenticated ? (
            <Button
              size="sm"
              variant="ghost"
              disabled={online.disabled || rowBusy}
              aria-describedby={online.reason ? reasonId : undefined}
              onClick={onSignOut}
            >
              <LogOut aria-hidden />
              {t('webSetCapabilities.mcpSignOut')}
            </Button>
          ) : null}
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={t('webSetCapabilities.mcpEdit', { name: server.name })}
            onClick={onEdit}
          >
            <Pencil />
          </Button>
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={t('webSetCapabilities.mcpRemoveNamed', { name: server.name })}
            onClick={onRemove}
          >
            <Trash2 />
          </Button>
        </div>
      </div>
      {state.tone === 'offline' && status?.retry ? (
        <p className="pl-12 text-small break-words text-text-muted">{state.detail}</p>
      ) : null}
      {riskKey ? (
        <p id={riskId} className="flex items-start gap-1.5 pl-12 text-small text-text-muted">
          <TriangleAlert className="mt-0.5 size-3.5 shrink-0 text-warn" aria-hidden />
          {t(riskKey)}
        </p>
      ) : null}
      {run.reason && !online.disabled && statusAvailable && runtimeOn && !status?.connected ? (
        <p id={rowReasonId} className="pl-12 text-small text-text-muted">
          {run.reason}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="set-row-error ml-12 mt-0">
          <XCircle className="size-3.5 shrink-0" aria-hidden data-status-icon />
          {error}
        </p>
      ) : null}
    </div>
  )
}

interface ServerFormProps {
  draft: McpServerDraft
  servers: McpServerConfig[]
  onChange: (draft: McpServerDraft) => void
  onClose: () => void
  onSave: (server: McpServerConfig, originalName: string | null) => void
}

function ServerDialog({
  draft,
  adding,
  ...props
}: Omit<ServerFormProps, 'draft'> & { draft: McpServerDraft | null; adding: boolean }) {
  return (
    <Dialog open={draft !== null} onOpenChange={(next) => (next ? undefined : props.onClose())}>
      <DialogContent className="max-w-lg">
        {draft ? (
          <>
            <DialogHeader>
              <DialogTitle>
                {adding
                  ? t('webSetCapabilities.mcpAddTitle')
                  : t('webSetCapabilities.mcpEditTitle')}
              </DialogTitle>
              <DialogDescription>{t('webSetCapabilities.mcpDialogBody')}</DialogDescription>
            </DialogHeader>
            {adding ? (
              <AddServer draft={draft} {...props} />
            ) : (
              <>
                <PresetInfo preset={presetFor(draft)} />
                <ServerForm draft={draft} {...props} />
              </>
            )}
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  )
}

const CUSTOM = 'custom'

/** The form with a choice of what to start from: nothing, or a preset. */
function AddServer({ draft, servers, onChange, ...props }: ServerFormProps) {
  const name = useId()
  const [choice, setChoice] = useState(CUSTOM)
  // What was typed under each choice, so looking at another one loses nothing.
  const [drafts, setDrafts] = useState<Record<string, McpServerDraft>>({})
  const chosen = MCP_PRESETS.find((p) => p.id === choice)

  const choose = (id: string, preset?: McpPreset) => {
    setDrafts({ ...drafts, [choice]: draft })
    setChoice(id)
    onChange(drafts[id] ?? (preset ? presetDraft(preset, servers) : createServerDraft()))
  }
  const option = (id: string, label: string, icon: React.ReactNode, preset?: McpPreset) => (
    <label
      key={id}
      className={cn(
        'press flex min-h-11 cursor-pointer items-center gap-3 rounded-control border px-3 py-2 has-focus-visible:ring-2 has-focus-visible:ring-ring',
        id === choice
          ? 'border-accent/60 bg-accent-tint'
          : 'border-border bg-surface-1 hover:bg-surface-2',
      )}
    >
      <input
        type="radio"
        name={name}
        value={id}
        checked={id === choice}
        onChange={() => choose(id, preset)}
        className="size-4 shrink-0 accent-[var(--accent)]"
      />
      {icon}
      <span className="min-w-0 font-medium">{label}</span>
    </label>
  )

  return (
    <>
      <fieldset className="min-w-0">
        <legend className="mb-1.5 font-medium">{t('webSetCapabilities.mcpStartFrom')}</legend>
        <div className="grid gap-2 sm:grid-cols-2">
          {option(
            CUSTOM,
            t('webSetCapabilities.mcpCustom'),
            <Plug aria-hidden className="size-5 shrink-0 text-text-muted" />,
          )}
          {MCP_PRESETS.map((preset) =>
            option(
              preset.id,
              t(preset.titleKey),
              <img src={preset.icon} alt="" className="size-5 shrink-0 rounded-sm" />,
              preset,
            ),
          )}
        </div>
      </fieldset>
      <PresetInfo preset={presetFor(draft) ?? chosen} />
      {draft.originalName ? (
        <Notice role="status" className="py-2 text-small">
          {t('webSetCapabilities.mcpPresetExisting', { name: draft.originalName })}
        </Notice>
      ) : null}
      {/* Keyed by the choice: errors belong to the draft they were found in. */}
      <ServerForm key={choice} draft={draft} servers={servers} onChange={onChange} {...props} />
    </>
  )
}

/** What a preset is for, how it signs in, its guide, and its risk. */
function PresetInfo({ preset }: { preset?: McpPreset }) {
  if (!preset) return null
  return (
    <div className="flex flex-col gap-2 text-small text-text-muted">
      <p>
        {t(preset.purposeKey)}{' '}
        {preset.auth === 'oauth' ? <>{t('webSetCapabilities.mcpPresetOAuth')} </> : null}
        <a
          href={preset.helpUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-accent underline-offset-4 hover:underline"
        >
          {t('webSetCapabilities.mcpPresetGuide')}
          <ExternalLink aria-hidden className="size-3.5" />
        </a>
      </p>
      {preset.riskKey ? (
        <Notice role="note" tone="warn" className="py-2 text-small">
          {t(preset.riskKey)}
        </Notice>
      ) : null}
    </div>
  )
}

function Field({
  label,
  help,
  error,
  children,
  id,
}: {
  label: string
  help?: string
  error?: string
  children: React.ReactNode
  id: string
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="font-medium">
        {label}
      </label>
      {children}
      {help ? (
        <p id={`${id}-help`} className="set-row-help">
          {help}
        </p>
      ) : null}
      {error ? (
        <p id={`${id}-error`} role="alert" className="set-row-error mt-0">
          <XCircle className="size-3.5 shrink-0" aria-hidden data-status-icon />
          {error}
        </p>
      ) : null}
    </div>
  )
}

function ServerForm({ draft, servers, onChange, onClose, onSave }: ServerFormProps) {
  const id = useId()
  const [errors, setErrors] = useState<McpDraftErrors>({})
  const [headersShown, toggleHeaders] = useReveal()
  const http = draft.transport !== 'stdio'

  const update = <K extends keyof McpServerDraft>(key: K, value: McpServerDraft[K]) => {
    onChange({ ...draft, [key]: value })
    setErrors((prev) => ({ ...prev, [key]: undefined }))
  }
  const described = (key: string, help: boolean, error?: string) =>
    [help ? `${id}-${key}-help` : '', error ? `${id}-${key}-error` : '']
      .filter(Boolean)
      .join(' ') || undefined

  return (
    <form
      noValidate
      className="flex flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault()
        const next = validateServerDraft(draft, servers)
        setErrors(next)
        if (Object.values(next).some(Boolean)) return
        onSave(serverFromDraft(draft), draft.originalName)
      }}
    >
      <Field
        id={`${id}-name`}
        label={t('webSetCapabilities.mcpFieldName')}
        help={t('webSetCapabilities.mcpFieldNameHelp')}
        error={errors.name}
      >
        <Input
          id={`${id}-name`}
          value={draft.name}
          maxLength={64}
          autoComplete="off"
          aria-invalid={errors.name ? true : undefined}
          aria-describedby={described('name', true, errors.name)}
          onChange={(e) => update('name', e.target.value)}
        />
      </Field>

      <Field id={`${id}-transport`} label={t('webSetCapabilities.mcpFieldTransport')}>
        <Select
          id={`${id}-transport`}
          value={draft.transport}
          onChange={(e) => {
            const transport = e.target.value as McpTransport
            onChange({
              ...draft,
              transport,
              oauth: transport === 'streamable_http' ? draft.oauth : false,
            })
          }}
        >
          {(['streamable_http', 'sse', 'stdio'] as const).map((value) => (
            <option key={value} value={value}>
              {transportLabel(value)}
            </option>
          ))}
        </Select>
      </Field>

      {http ? (
        <>
          <Field id={`${id}-url`} label={t('webSetCapabilities.mcpFieldUrl')} error={errors.url}>
            <Input
              id={`${id}-url`}
              type="url"
              value={draft.url}
              autoComplete="url"
              placeholder={t('webSetCapabilities.mcpFieldUrlPlaceholder')}
              aria-invalid={errors.url ? true : undefined}
              aria-describedby={described('url', false, errors.url)}
              onChange={(e) => update('url', e.target.value)}
            />
          </Field>
          {draft.transport === 'streamable_http' ? (
            <div className="flex items-start justify-between gap-4 rounded-control border border-border bg-surface-2/60 px-3 py-2.5">
              <div className="min-w-0">
                <label htmlFor={`${id}-oauth`} className="font-medium">
                  {t('webSetCapabilities.mcpFieldOAuth')}
                </label>
                <p id={`${id}-oauth-help`} className="set-row-help">
                  {t('webSetCapabilities.mcpFieldOAuthHelp')}
                </p>
              </div>
              <Switch
                id={`${id}-oauth`}
                checked={draft.oauth}
                aria-describedby={`${id}-oauth-help`}
                onCheckedChange={(v) => update('oauth', v)}
              />
            </div>
          ) : null}
          <Field
            id={`${id}-headers`}
            label={t('webSetCapabilities.mcpFieldHeaders')}
            help={t('webSetCapabilities.mcpFieldHeadersHelp')}
            error={errors.headers}
          >
            <div className="relative">
              {/* Headers usually carry credentials, so they stay masked until revealed. */}
              <Textarea
                id={`${id}-headers`}
                rows={4}
                spellCheck={false}
                className={cn(
                  'pr-10 font-mono text-small',
                  !headersShown && '[-webkit-text-security:disc]',
                )}
                value={draft.headers}
                aria-invalid={errors.headers ? true : undefined}
                aria-describedby={described('headers', true, errors.headers)}
                onChange={(e) => update('headers', e.target.value)}
              />
              <Button
                size="icon-sm"
                variant="ghost"
                className="absolute top-1.5 right-1.5 text-text-muted hover:text-text"
                aria-label={
                  headersShown ? t('webSetCapabilities.hide') : t('webSetCapabilities.reveal')
                }
                aria-pressed={headersShown}
                onClick={toggleHeaders}
              >
                {headersShown ? <EyeOff /> : <Eye />}
              </Button>
            </div>
          </Field>
        </>
      ) : (
        <>
          <Field
            id={`${id}-command`}
            label={t('webSetCapabilities.mcpFieldCommand')}
            error={errors.command}
          >
            <Input
              id={`${id}-command`}
              className="font-mono"
              value={draft.command}
              autoComplete="off"
              placeholder={t('webSetCapabilities.mcpFieldCommandPlaceholder')}
              aria-invalid={errors.command ? true : undefined}
              aria-describedby={described('command', false, errors.command)}
              onChange={(e) => update('command', e.target.value)}
            />
          </Field>
          <Field
            id={`${id}-args`}
            label={t('webSetCapabilities.mcpFieldArgs')}
            help={t('webSetCapabilities.mcpFieldArgsHelp')}
            error={errors.args}
          >
            {/* A text area, because an argument may hold a line break. */}
            <Textarea
              id={`${id}-args`}
              rows={2}
              spellCheck={false}
              className="font-mono"
              value={draft.args}
              aria-invalid={errors.args ? true : undefined}
              aria-describedby={described('args', true, errors.args)}
              onChange={(e) => update('args', e.target.value)}
            />
          </Field>
        </>
      )}

      <Field
        id={`${id}-timeout`}
        label={t('webSetCapabilities.mcpFieldTimeout')}
        error={errors.timeout}
      >
        <Input
          id={`${id}-timeout`}
          type="number"
          min={1}
          max={600}
          className="max-w-32 tabular-nums"
          value={draft.timeout}
          aria-invalid={errors.timeout ? true : undefined}
          aria-describedby={described('timeout', false, errors.timeout)}
          onChange={(e) => update('timeout', e.target.value)}
        />
      </Field>

      <DialogFooter>
        <Button variant="ghost" onClick={onClose}>
          {t('webCommon.cancel')}
        </Button>
        <Button type="submit" variant="primary">
          {t('webSetCapabilities.mcpStage')}
        </Button>
      </DialogFooter>
    </form>
  )
}
