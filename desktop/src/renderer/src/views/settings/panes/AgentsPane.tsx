import '../agents.css'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bot, Copy, Lock, MessageSquare, Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { ModalShell } from '@/components/ModalShell'
import { useConnection } from '@/stores/connection'
import { agentDisplay, agentToForm, type AgentForm, type RawAgent } from '@/views/agents/logic'
import { sessionPath } from '~/components/sidebar/SessionRow'
import { Button } from '~/components/ui/button'
import { t, type MessageKey } from '~/i18n'
import { useDeviceAccess } from '~/stores/device-access'
import { useSettings } from '~/stores/settings'
import { useUi } from '~/stores/ui'
import {
  agentCounts,
  agentOwner,
  copySeed,
  EMPTY_FORM,
  errorCode,
  errorText,
  filterAgents,
  OWNER_REQUIRED,
  SEARCH_FROM,
} from '../agents-logic'
import { clearFocus, jumpTo, registerJump, takeFocus } from '../overview/jumps'
import { Card, Empty, Head, Notice, Pill, Stat, Stats } from '../parts'
import { AgentSheet } from './AgentSheet'
import { useAgentsLock } from './agents-lock'
import { clearOnEscape, keepFocus, useArrivalFocus } from './focus'
import { readOnlyAdvice } from './trading-access'

/** Under the `['agents']` prefix, so a write here also refreshes the pickers that list agents. */
export const AGENTS_KEY = ['agents', 'settings'] as const

function fill(key: MessageKey, vars: Record<string, string | number>): string {
  return Object.entries(vars).reduce(
    (text, [name, value]) => text.replace(`{${name}}`, String(value)),
    t(key),
  )
}

type Sheet = { mode: 'create' | 'edit'; seed: AgentForm }

/**
 * Settings › Agents: the web console's Agents screen in the app's vocabulary.
 * Same RPCs (`agents.list/create/update/delete`) and the same form logic, so
 * the two surfaces read and write an agent identically. The registry is the
 * gateway owner's: a window that proved no owner reads it and says why it
 * cannot change it.
 */
export function AgentsPane() {
  useArrivalFocus('agents')
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const connected = useConnection((s) => s.state === 'connected')
  const closeSettings = useUi((s) => s.closeSettings)
  const gateway = useSettings((s) => s.settings.gateway)
  // A gateway that predates the standing only says so by refusing a write.
  const [refused, setRefused] = useState(false)
  const locked = useAgentsLock()
  // The pane's own copy tells a pairing wait apart from an unproved window.
  const pairing = useDeviceAccess((s) => s.enroll)
  const readOnly = locked || refused
  const lockReason = readOnly ? t('settings.agents.readOnly.reason') : null

  const [query, setQuery] = useState('')
  // The chat's agent switcher jumps here for "New agent…": open the create sheet.
  const [sheet, setSheet] = useState<Sheet | null>(() =>
    takeFocus('agents') === 'new' && !readOnly ? { mode: 'create', seed: { ...EMPTY_FORM } } : null,
  )
  // The wish is spent once the pane has seen it: a later visit within the
  // jump's 2 s must not open the sheet again.
  useEffect(() => clearFocus('agents'), [])
  useEffect(
    () =>
      registerJump('agents', (focus) => {
        if (focus !== 'new') return
        clearFocus('agents')
        if (!readOnly) setSheet({ mode: 'create', seed: { ...EMPTY_FORM } })
      }),
    [readOnly],
  )
  const [deleting, setDeleting] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const newRef = useRef<HTMLButtonElement>(null)

  const list = useQuery<RawAgent[]>({
    queryKey: AGENTS_KEY,
    enabled: connected,
    refetchOnWindowFocus: false,
    queryFn: async () => {
      const data = await rpc.call<{ agents?: RawAgent[] }>('agents.list', {})
      return data?.agents ?? []
    },
  })
  const agents = useMemo(() => list.data ?? [], [list.data])
  const shown = useMemo(() => filterAgents(agents, query), [agents, query])
  const counts = useMemo(() => agentCounts(agents), [agents])

  const refresh = () => queryClient.invalidateQueries({ queryKey: ['agents'] })

  /** Back on an agent's row once the control that held focus is gone or greyed out. */
  function focusRow(id: string) {
    keepFocus(listRef.current ?? newRef.current, () => {
      const rows = listRef.current?.querySelectorAll<HTMLElement>('[data-agent]') ?? []
      const row = Array.from(rows).find((el) => el.dataset.agent === id)
      return row?.querySelector<HTMLElement>('button:not(:disabled)') ?? newRef.current
    })
  }

  const remove = useMutation({
    mutationFn: (id: string) => rpc.call('agents.delete', { id }),
    onMutate: (id) => setBusy(id),
    onSuccess: async (_data, id) => {
      toast.success(fill('settings.agents.toast.deleted', { id }), { id: 'stg-agents' })
      await refresh()
    },
    onError: (error, id) => {
      if (errorCode(error) === OWNER_REQUIRED) {
        setRefused(true)
        toast.error(t('settings.agents.toast.refused'), { id: 'stg-agents' })
      } else {
        toast.error(fill('settings.agents.toast.deleteFailed', { id, message: errorText(error) }), {
          id: 'stg-agents',
        })
      }
    },
    onSettled: (_data, _error, id) => {
      setBusy(null)
      // The row and its buttons went with the agent: keep focus in the sheet.
      focusRow(id)
    },
  })

  const chat = useMutation({
    mutationFn: (id: string) => rpc.call<{ key?: string }>('sessions.create', { agentId: id }),
    onMutate: (id) => setBusy(id),
    onSuccess: (res) => {
      void queryClient.invalidateQueries({ queryKey: ['sessions'] })
      if (!res?.key) return
      closeSettings()
      void navigate(sessionPath(res.key))
    },
    onError: (error, id) =>
      toast.error(fill('settings.agents.toast.chatFailed', { id, message: errorText(error) }), {
        id: 'stg-agents',
      }),
    onSettled: (_data, _error, id) => {
      setBusy(null)
      focusRow(id)
    },
  })

  const head = (
    <Head
      title={t('settings.section.agents')}
      blurb={t('settings.section.agents.blurb')}
      action={
        connected && !list.isError ? (
          <>
            <Button
              variant="ghost"
              size="icon"
              disabled={list.isFetching}
              aria-label={t('settings.agents.refresh')}
              title={t('settings.agents.refresh')}
              onClick={() => void refresh()}
            >
              <RefreshCw
                className={list.isFetching ? 'size-3.5 stg-spin' : 'size-3.5'}
                strokeWidth={2}
                aria-hidden
              />
            </Button>
            <Button
              ref={newRef}
              variant="primary"
              disabled={readOnly}
              title={lockReason ?? undefined}
              onClick={() => setSheet({ mode: 'create', seed: { ...EMPTY_FORM } })}
            >
              <Plus className="size-3.5" strokeWidth={2} aria-hidden />
              {t('settings.agents.new')}
            </Button>
          </>
        ) : undefined
      }
    />
  )

  if (!connected) {
    return (
      <>
        {head}
        <Notice tone="info">{t('settings.offline')}</Notice>
      </>
    )
  }

  if (list.isError) {
    return (
      <>
        {head}
        <Notice
          tone="danger"
          action={<Button onClick={() => void list.refetch()}>{t('settings.agents.retry')}</Button>}
        >
          {`${t('settings.agents.loadError')}: ${errorText(list.error)}`}
        </Notice>
      </>
    )
  }

  const ready = list.isSuccess
  return (
    <>
      {head}

      {readOnly ? (
        <Notice
          tone="info"
          action={
            <Button
              onClick={() => {
                jumpTo('gateway')
                // This page (and the button) goes; the rail's Gateway item takes focus.
                keepFocus(null, () => document.getElementById('stg-rail-gateway'))
              }}
            >
              {t('settings.agents.readOnly.open')}
            </Button>
          }
        >
          <span className="stg-notice__title" data-testid="agents-readonly">
            {t('settings.agents.readOnly.title')}
          </span>
          {t(`settings.agents.readOnly.${readOnlyAdvice(gateway, pairing)}`)}
        </Notice>
      ) : null}

      <Stats label={t('settings.agents.stats')}>
        <Stat label={t('settings.agents.stat.total')} value={ready ? counts.total : '—'} />
        <Stat
          label={t('settings.agents.stat.custom')}
          hint={t('settings.agents.stat.custom.help')}
          value={ready ? counts.custom : '—'}
          tone={ready && counts.custom > 0 ? 'ok' : undefined}
        />
        <Stat
          label={t('settings.agents.stat.disabled')}
          hint={t('settings.agents.stat.disabled.help')}
          value={ready ? counts.disabled : '—'}
          tone={counts.disabled > 0 ? 'warn' : undefined}
        />
      </Stats>

      {agents.length >= SEARCH_FROM ? (
        <div className="env-toolbar">
          <input
            className="mac-input"
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => clearOnEscape(e, query, () => setQuery(''))}
            placeholder={t('settings.agents.search')}
            aria-label={t('settings.agents.search')}
            autoComplete="off"
            spellCheck={false}
          />
        </div>
      ) : null}

      <Card title={t('settings.agents.list')} blurb={t('settings.agents.list.blurb')}>
        <div ref={listRef}>
          {!ready ? (
            <p className="agt-quiet" role="status">
              {t('settings.agents.loading')}
            </p>
          ) : agents.length === 0 ? (
            <Empty
              icon={<Bot strokeWidth={1.75} />}
              title={t('settings.agents.empty.title')}
              body={t('settings.agents.empty.body')}
            />
          ) : shown.length === 0 ? (
            <p className="agt-quiet">{t('settings.agents.noMatch')}</p>
          ) : (
            <ul className="agt-list" aria-label={t('settings.agents.list')}>
              {shown.map((agent) => {
                const id = agentDisplay(agent).id
                return (
                  <AgentRow
                    key={id}
                    agent={agent}
                    busy={busy === id}
                    lockReason={lockReason}
                    onChat={() => chat.mutate(id)}
                    onEdit={() => setSheet({ mode: 'edit', seed: agentToForm(agent) })}
                    onCustomize={() => setSheet({ mode: 'create', seed: copySeed(agent, agents) })}
                    onDelete={() => setDeleting(id)}
                  />
                )
              })}
            </ul>
          )}
        </div>
      </Card>

      {sheet ? (
        <AgentSheet
          key={`${sheet.mode}:${sheet.seed.id}`}
          mode={sheet.mode}
          seed={sheet.seed}
          agents={agents}
          lockReason={lockReason}
          onClose={() => setSheet(null)}
          onRefused={() => setRefused(true)}
          onSaved={(id) => {
            setSheet(null)
            // A search that hid the new agent would make the save look lost.
            setQuery('')
            void refresh().then(() => focusRow(id))
          }}
        />
      ) : null}

      {deleting ? (
        <DeleteDialog
          id={deleting}
          onCancel={() => setDeleting(null)}
          onConfirm={() => {
            const id = deleting
            setDeleting(null)
            remove.mutate(id)
          }}
        />
      ) : null}
    </>
  )
}

function AgentRow({
  agent,
  busy,
  lockReason,
  onChat,
  onEdit,
  onCustomize,
  onDelete,
}: {
  agent: RawAgent
  busy: boolean
  lockReason: string | null
  onChat: () => void
  onEdit: () => void
  onCustomize: () => void
  onDelete: () => void
}) {
  const d = agentDisplay(agent)
  const owner = agentOwner(agent)
  const off = agent.enabled === false
  const locked = lockReason !== null
  const meta = [
    d.model,
    d.toolCount === 1
      ? t('settings.agents.meta.tools.one')
      : d.toolCount > 1
        ? fill('settings.agents.meta.tools', { n: d.toolCount })
        : '',
    d.skillCount === 1
      ? t('settings.agents.meta.skills.one')
      : d.skillCount > 1
        ? fill('settings.agents.meta.skills', { n: d.skillCount })
        : '',
  ].filter(Boolean)

  return (
    <li className="agt-row" data-agent={d.id} data-off={off ? 'true' : undefined}>
      <span className="agt-glyph" data-owner={owner} aria-hidden>
        <Bot strokeWidth={1.75} />
      </span>
      <div className="agt-row__text">
        <div className="agt-row__title">
          <span className="agt-row__name">{d.name}</span>
          <span className="mac-chip" data-tone={owner === 'custom' ? 'primary' : undefined}>
            {owner === 'custom' ? null : (
              <Lock className="size-2.5" strokeWidth={2.5} aria-hidden />
            )}
            {t(`settings.agents.kind.${owner}`)}
          </span>
          {off ? <Pill tone="warn">{t('settings.agents.off')}</Pill> : null}
        </div>
        <div className="agt-row__meta">
          <code>{d.id}</code>
          {meta.map((part) => (
            <span key={part}>{part}</span>
          ))}
        </div>
        {d.description ? <p className="agt-row__blurb">{d.description}</p> : null}
        {d.toolChips.length > 0 ? (
          <ul className="agt-tools" aria-label={fill('settings.agents.tools', { id: d.id })}>
            {d.toolChips.map((tool) => (
              <li key={tool} className="mac-chip">
                {tool}
              </li>
            ))}
            {d.overflow > 0 ? <li className="agt-tools__more">+{d.overflow}</li> : null}
          </ul>
        ) : null}
        {owner === 'custom' ? null : (
          <p className="agt-row__lock">{t(`settings.agents.locked.${owner}`)}</p>
        )}
      </div>
      <div className="agt-row__actions">
        {owner === 'desk' ? null : (
          <Button
            disabled={busy}
            aria-label={fill('settings.agents.chat.label', { id: d.id })}
            onClick={onChat}
          >
            <MessageSquare className="size-3.5" strokeWidth={2} aria-hidden />
            {t('settings.agents.chat')}
          </Button>
        )}
        {owner === 'builtin' ? (
          <Button
            disabled={busy || locked}
            title={lockReason ?? undefined}
            aria-label={fill('settings.agents.customize.label', { id: d.id })}
            onClick={onCustomize}
          >
            <Copy className="size-3.5" strokeWidth={2} aria-hidden />
            {t('settings.agents.customize')}
          </Button>
        ) : null}
        {owner === 'custom' ? (
          <>
            <Button
              disabled={busy || locked}
              title={lockReason ?? undefined}
              aria-label={fill('settings.agents.edit.label', { id: d.id })}
              onClick={onEdit}
            >
              <Pencil className="size-3.5" strokeWidth={2} aria-hidden />
              {t('settings.agents.edit')}
            </Button>
            <Button
              variant="ghost"
              size="icon"
              disabled={busy || locked}
              title={lockReason ?? undefined}
              aria-label={fill('settings.agents.delete.label', { id: d.id })}
              onClick={onDelete}
            >
              <Trash2 className="size-3.5" strokeWidth={2} aria-hidden />
            </Button>
          </>
        ) : null}
      </div>
    </li>
  )
}

function DeleteDialog({
  id,
  onCancel,
  onConfirm,
}: {
  id: string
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
      <h2 id={titleId}>{fill('settings.agents.confirmDelete.title', { id })}</h2>
      <p id={bodyId}>{t('settings.agents.confirmDelete.body')}</p>
      <div className="stg-confirm__actions">
        <Button onClick={onCancel}>{t('settings.agents.confirmDelete.cancel')}</Button>
        <Button variant="danger" onClick={onConfirm}>
          {t('settings.agents.confirmDelete.confirm')}
        </Button>
      </div>
    </ModalShell>
  )
}
