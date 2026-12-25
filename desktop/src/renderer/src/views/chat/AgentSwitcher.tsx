import './agent-switcher.css'
import { Bot, Check, LoaderCircle, Plus, Search, Settings2 } from 'lucide-react'
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { Floating, moveActive, type Box } from '~/views/flows/Floating'
import { t } from '~/i18n'
import { shortAge } from '~/lib/relative-time'
import { cn } from '~/lib/utils'
import type { SessionRow } from '~/stores/sessions'
import { useUi } from '~/stores/ui'
import { SubagentAvatar } from '~/views/session/SubagentAvatar'
import { jumpTo } from '../settings/overview/jumps'
import { useAgentsLock } from '../settings/panes/agents-lock'
import {
  buildSwitcherAgents,
  groupSwitcherAgents,
  type RegistryAgent,
  type SwitcherAgent,
} from './agent-switcher-logic'
import { DEFAULT_AGENT } from './home-targets'

/** How long a lookup of an agent's newest chat may take before it is a new chat. */
const LOOKUP_TIMEOUT_MS = 8000

export type SwitchMode = 'open' | 'new'

/** The agent's face: the AgentOS mark for `main`, a seeded tile for the rest. */
export function AgentFace({ id, size }: { id: string; size: number }) {
  if (id === DEFAULT_AGENT) {
    return (
      <span className="asw-face" style={{ width: size, height: size }} aria-hidden>
        <Bot style={{ width: size * 0.62, height: size * 0.62 }} strokeWidth={1.75} />
      </span>
    )
  }
  return <SubagentAvatar seed={`agent:${id}`} size={size} />
}

function ageLabel(at: number | null, now: number): string {
  if (at === null) return t('chat.agentSwitcher.noChats')
  const age = shortAge(at, now)
  return age === 'now'
    ? t('chat.agentSwitcher.justNow')
    : t('chat.agentSwitcher.ago').replace('{age}', age)
}

/**
 * The chat header's agent switcher: a search box over the registry's agents,
 * built on the same floating panel and combobox keys as the model pickers.
 * Focus stays in the field and the arrows move `aria-activedescendant`.
 * Enter opens the agent's newest chat (its row, or a new chat when it has
 * none), ⌘Enter always starts a new chat, Escape closes.
 */
export function AgentSwitcher({
  anchor,
  currentId,
  registry,
  rows,
  lookup,
  onSwitch,
  onClose,
}: {
  anchor: Box
  currentId: string
  registry: readonly RegistryAgent[]
  rows: readonly SessionRow[]
  /**
   * Looks for an agent's newest session beyond the loaded rows. Without it a
   * switch to an agent with none loaded is a new chat at once.
   */
  lookup?: (agentId: string) => Promise<SessionRow | null>
  onSwitch: (agent: SwitcherAgent, mode: SwitchMode) => void
  /** `restoreFocus`: put the keyboard back on the trigger (not when leaving for Settings). */
  onClose: (restoreFocus: boolean) => void
}) {
  const listId = useId()
  const locked = useAgentsLock()
  const openSettings = useUi((s) => s.openSettings)
  const [query, setQuery] = useState('')
  const [now] = useState(() => Date.now())

  const agents = useMemo(
    () => buildSwitcherAgents(registry, rows, currentId),
    [registry, rows, currentId],
  )
  const groups = useMemo(() => groupSwitcherAgents(agents, query), [agents, query])
  const shown = useMemo(() => groups.flatMap((g) => g.agents), [groups])
  // Switched-off agents are listed, greyed, and skipped by the keys.
  const navigable = useMemo(() => shown.filter((a) => a.enabled), [shown])
  const [active, setActive] = useState(() =>
    Math.max(
      0,
      navigable.findIndex((a) => a.id === currentId),
    ),
  )
  const activeAgent = navigable[Math.min(active, navigable.length - 1)]
  const optionId = (id: string) => `${listId}-${id}`

  useEffect(() => {
    if (!activeAgent) return
    document.getElementById(optionId(activeAgent.id))?.scrollIntoView?.({ block: 'nearest' })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeAgent?.id])

  // The agent whose lookup is in flight, and which lookup is the live one: a
  // result that comes back after the panel closed or the chat changed is dropped.
  const [pending, setPending] = useState<string | null>(null)
  const lookupToken = useRef(0)
  // The lookup's timeout, held so closing or unmounting can stop it instead
  // of leaving it to fire into a panel that is already gone.
  const lookupTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const clearLookupTimer = () => {
    clearTimeout(lookupTimer.current)
    lookupTimer.current = undefined
  }
  useEffect(() => {
    const token = lookupToken
    return () => {
      token.current += 1
    }
  }, [currentId])
  useEffect(() => () => clearTimeout(lookupTimer.current), [])
  const close = (restoreFocus: boolean) => {
    clearLookupTimer()
    onClose(restoreFocus)
  }

  const choose = (agent: SwitcherAgent, mode: SwitchMode) => {
    // One lookup at a time; a new chat never waits for one (it looks at nothing).
    if (!agent.enabled || (pending && mode === 'open')) return
    // Picking the agent you are already in is a no-op; ⌘Enter still starts a fresh chat there.
    if (mode === 'open' && agent.id === currentId) {
      close(true)
      return
    }
    if (mode === 'open' && !agent.newestKey && lookup) {
      const token = ++lookupToken.current
      setPending(agent.id)
      // A gateway that never answers must not hold the panel: after a while it is a new chat.
      clearLookupTimer()
      const gone = new Promise<null>((resolve) => {
        lookupTimer.current = setTimeout(() => resolve(null), LOOKUP_TIMEOUT_MS)
      })
      void Promise.race([lookup(agent.id), gone]).then((found) => {
        clearLookupTimer()
        if (token !== lookupToken.current) return
        onSwitch(
          found ? { ...agent, newestKey: found.key, lastActive: found.updatedAt } : agent,
          'open',
        )
        close(true)
      })
      return
    }
    if (mode === 'new') {
      // Drop a pending lookup explicitly: a new chat must not be overtaken by
      // its result, without relying on the panel unmounting to drop it.
      lookupToken.current += 1
      clearLookupTimer()
    }
    onSwitch(agent, mode)
    close(true)
  }

  const newAgent = () => {
    if (locked) return
    jumpTo('agents', 'new')
    openSettings('agents')
    close(false)
  }
  const manage = () => {
    openSettings('agents')
    close(false)
  }

  const searching = query.trim().length > 0
  // An empty registry is a list that has not arrived (or failed): say nothing.
  const single = registry.length > 0 && agents.length === 1 && !searching
  const heading = (key: 'recent' | 'all') =>
    key === 'recent' ? t('chat.agentSwitcher.recent') : t('chat.agentSwitcher.all')

  return (
    <Floating
      anchor={anchor}
      onClose={() => close(true)}
      label={t('chat.agentSwitcher.title')}
      className="asw-pop"
    >
      <div className="asw-search">
        <Search className="size-3.5" strokeWidth={1.75} aria-hidden />
        <input
          data-autofocus
          role="combobox"
          aria-expanded
          aria-controls={listId}
          aria-activedescendant={activeAgent ? optionId(activeAgent.id) : undefined}
          aria-autocomplete="list"
          aria-describedby={`${listId}-hint`}
          value={query}
          placeholder={t('chat.agentSwitcher.search')}
          aria-label={t('chat.agentSwitcher.search')}
          onChange={(e) => {
            setQuery(e.target.value)
            setActive(0)
          }}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
              const next = moveActive(e.key, active, navigable.length)
              e.preventDefault()
              if (next !== null) setActive(next)
            } else if (e.key === 'Enter') {
              e.preventDefault()
              if (activeAgent) choose(activeAgent, e.metaKey || e.ctrlKey ? 'new' : 'open')
            }
          }}
        />
        <kbd className="asw-kbd" aria-hidden>
          ⌘J
        </kbd>
      </div>
      <div
        id={listId}
        className="asw-list"
        role="listbox"
        aria-label={t('chat.agentSwitcher.title')}
      >
        {groups.map((g) => (
          <div key={g.key} role="group" aria-label={heading(g.key)}>
            {g.key === 'recent' || groups.length > 1 || !searching ? (
              <div className="asw-group" aria-hidden>
                {heading(g.key)}
              </div>
            ) : null}
            {g.agents.map((a) => {
              const isCurrent = a.id === currentId
              const isActive = a.id === activeAgent?.id
              return (
                <div
                  key={a.id}
                  id={optionId(a.id)}
                  role="option"
                  aria-selected={isActive}
                  aria-current={isCurrent ? 'true' : undefined}
                  aria-disabled={a.enabled ? undefined : true}
                  aria-busy={pending === a.id || undefined}
                  title={a.description || undefined}
                  className={cn(
                    'asw-row',
                    isActive && 'is-active',
                    !a.enabled && 'is-off',
                    pending === a.id && 'is-pending',
                  )}
                  onMouseEnter={() => {
                    const at = navigable.findIndex((n) => n.id === a.id)
                    if (at >= 0) setActive(at)
                  }}
                  onClick={() => choose(a, 'open')}
                >
                  <AgentFace id={a.id} size={24} />
                  <span className="asw-row__text">
                    <span className="asw-row__name">{a.name}</span>
                    <span className="asw-row__meta">
                      {[a.id, a.model, a.enabled ? ageLabel(a.lastActive, now) : '']
                        .filter(Boolean)
                        .join(' · ')}
                    </span>
                  </span>
                  {!a.enabled ? (
                    <span className="asw-row__off">{t('chat.agentSwitcher.off')}</span>
                  ) : (
                    <>
                      <span
                        className="asw-row__new"
                        data-testid={`asw-new-${a.id}`}
                        aria-hidden
                        onClick={(e) => {
                          e.stopPropagation()
                          choose(a, 'new')
                        }}
                      >
                        {t('chat.agentSwitcher.newChat')} <kbd className="asw-kbd">⌘↵</kbd>
                      </span>
                      <span className="asw-row__check" aria-hidden>
                        {pending === a.id ? (
                          <LoaderCircle className="asw-spin size-3.5" strokeWidth={2} />
                        ) : isCurrent ? (
                          <Check className="size-3.5" strokeWidth={2.25} />
                        ) : null}
                      </span>
                    </>
                  )}
                </div>
              )
            })}
          </div>
        ))}
        {shown.length === 0 && searching ? (
          <p className="asw-empty">
            {t('chat.agentSwitcher.empty').replace('{query}', query.trim())}
          </p>
        ) : null}
        {single ? <p className="asw-empty">{t('chat.agentSwitcher.single')}</p> : null}
      </div>
      <div className="asw-foot">
        <button
          type="button"
          className="asw-act"
          aria-disabled={locked || undefined}
          title={locked ? t('settings.agents.readOnly.reason') : undefined}
          onClick={newAgent}
        >
          <Plus className="size-3.5" strokeWidth={2} aria-hidden />
          {t('chat.agentSwitcher.new')}
        </button>
        <button type="button" className="asw-act" onClick={manage}>
          <Settings2 className="size-3.5" strokeWidth={1.75} aria-hidden />
          {t('chat.home.agent.manage')}
        </button>
      </div>
      <div className="asw-hint" aria-hidden>
        {t('chat.agentSwitcher.hint')}
      </div>
      <span role="status" className="sr-only">
        {pending ? t('chat.agentSwitcher.opening') : ''}
      </span>
      <span id={`${listId}-hint`} className="sr-only">
        {t('chat.agentSwitcher.hintSr')}
      </span>
    </Floating>
  )
}
