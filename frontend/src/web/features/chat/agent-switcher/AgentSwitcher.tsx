import * as PopoverPrimitive from '@radix-ui/react-popover'
import { Command } from 'cmdk'
import { Check, ChevronDown, Loader2, Plus, Search, Settings2 } from 'lucide-react'
import {
  useEffect,
  useId,
  useRef,
  useState,
  type MouseEvent,
  type ReactElement,
  type ReactNode,
  type RefObject,
} from 'react'
import { useNavigate } from 'react-router'
import { formatCombo, useKeyboardShortcut } from '@/components/KeyboardShortcuts'
import { isMac } from '@/components/shortcut-combo'
import { overlayDepth } from '@/components/overlay-layer'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webChat'
import '@/i18n/en/webPalette'
import '@/i18n/en/webShell'
import { cn } from '@/lib/utils'
import { Kbd } from '@/web/components/ui/kbd'
import { menuContentClass, menuLabelClass } from '@/web/components/ui/menu-styles'
import { OverlayLayer } from '@/web/components/ui/overlay-layer'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
  SheetTrigger,
} from '@/web/components/ui/sheet'
import { Skeleton } from '@/web/components/ui/states'
import { SimpleTooltip } from '@/web/components/ui/tooltip'
import { AGENT_SWITCH_KEY } from '@/web/features/palette/bindings'
import { useWriteGate } from '@/web/features/settings/sections/agents-gate'
import { useAgents, useSessionsList, type AgentOption } from '@/web/shell/session-data'
import { sessionKeyToPath } from '@/web/shell/session-url'
import { useMediaQuery } from '@/web/shell/use-media-query'
import { SubagentAvatar } from '../panels/session/SubagentAvatar'
import { AgentAvatar, AgentMark } from '../AgentAvatar'
import {
  agentLastActive,
  agentMatches,
  fetchNewestSessionFor,
  groupAgents,
  isOff,
  newestSessionFor,
  relativeAge,
} from './logic'
import { useAgentSwitcherRequest } from './store'

/** The agent's face: the AgentOS mark for `main`, else a mark seeded by its id. */
function AgentFace({ id, size, bare }: { id: string; size: number; bare?: boolean }) {
  if (id !== 'main') return <SubagentAvatar seed={`agent:${id}`} size={size} />
  return bare ? <AgentMark size={size} /> : <AgentAvatar size={size} />
}

export interface AgentSwitcherProps {
  /** The agent of the open chat, or the one the new chat is aimed at. */
  current: string | null
  /**
   * `/new`: choosing re-aims the page's draft at that agent. Without it
   * (an open session) choosing opens that agent's newest session, or a new chat.
   */
  onPick?(agentId: string): void
  /** `header`: a chip in the chat header. `composer`: a chip in the /new toolbar. */
  variant: 'header' | 'composer'
  /** The agent list is still loading: the chip waits, disabled. */
  loading?: boolean
  disabled?: boolean
  className?: string
}

/**
 * The chat's agent switcher: a trigger that opens a searchable list of agents
 * (a popover; a bottom sheet on phones). `Mod+J` and the palette open it too.
 */
export function AgentSwitcher({
  current,
  onPick,
  variant,
  loading,
  disabled: disabledProp,
  className,
}: AgentSwitcherProps) {
  const agents = useAgents()
  const phone = useMediaQuery('(max-width: 767px)')
  const coarse = useMediaQuery('(pointer: coarse)')
  const [open, setOpen] = useState(false)
  // Opened from the keyboard: the search takes focus even on a coarse pointer.
  const [byKeyboard, setByKeyboard] = useState(false)
  // Bumped whenever the switcher opens or closes (or goes away, or the agent changes):
  // a lookup started under an older value never navigates, even while the
  // sheet's exit animation keeps the panel mounted.
  const session = useRef(0)
  const disabled = disabledProp || !current
  const changeOpen = (next: boolean) => {
    if (!next) session.current += 1
    setOpen(next)
  }
  const openBy = (keyboard: boolean) => {
    setByKeyboard(keyboard)
    setOpen(true)
  }
  useEffect(() => {
    session.current += 1
    return () => {
      session.current += 1
    }
  }, [current, open])
  const name =
    agents.data?.find((a) => a.id === current)?.name ??
    current ??
    (loading ? t('webChat.newAgentLoading') : t('webChat.newAgent'))

  useKeyboardShortcut(
    {
      combo: AGENT_SWITCH_KEY,
      description: t('webPalette.bindAgent'),
      category: t('webPalette.categoryChat'),
      allowInInputs: true,
      // The open switcher is itself an overlay: the second press has to reach us.
      allowWithOverlays: true,
    },
    (e) => {
      e.preventDefault()
      if (open) changeOpen(false)
      else if (!disabled && overlayDepth() === 0) openBy(true)
    },
  )

  useEffect(
    () =>
      useAgentSwitcherRequest.subscribe(() => {
        if (!disabled) openBy(true)
      }),
    [disabled],
  )

  // How the chip was operated tells how the switcher was opened.
  const triggerInput = {
    // Keyboard and assistive-tech activations report detail 0, a real click 1+.
    onClick: (e: MouseEvent<HTMLButtonElement>) => setByKeyboard(e.detail === 0),
  }

  // The chip is the frame: the mark goes in bare. Where the chip folds to a
  // circle, an agent's own avatar fills it (`data-face`, chat-stage.css).
  const face = current ? <AgentFace id={current} size={18} bare /> : null
  const faceKind = !current || loading ? undefined : current === 'main' ? 'mark' : 'avatar'
  const label = current ? t('webChat.switchTrigger', { name }) : `${t('webChat.newAgent')}: ${name}`
  const trigger =
    variant === 'header' ? (
      <button
        type="button"
        disabled={disabled}
        aria-label={label}
        data-collapse
        data-face={faceKind}
        data-slot="agent-switcher-trigger"
        {...triggerInput}
        className={cn(
          'chat-meta-chip target group/trigger cursor-pointer transition-colors duration-[var(--duration-fast)]',
          'hover:border-border-strong hover:bg-surface-2 hover:text-text',
          'aria-expanded:border-border-strong aria-expanded:bg-surface-2 aria-expanded:text-text',
          className,
        )}
      >
        <span aria-hidden className="inline-flex shrink-0">
          {face}
        </span>
        <span className="hidden max-w-36 truncate @lg/chat:inline">{name}</span>
        <ChevronDown
          aria-hidden
          className="transition-transform duration-[var(--duration-fast)] group-aria-expanded/trigger:rotate-180 motion-reduce:transition-none"
        />
      </button>
    ) : (
      <button
        type="button"
        disabled={disabled}
        aria-label={label}
        data-collapse
        data-face={faceKind}
        data-slot="agent-switcher-trigger"
        {...triggerInput}
        className={cn('chat-tool-chip target', className)}
      >
        {loading ? <Loader2 className="motion-status animate-spin" aria-hidden /> : face}
        <span className="chat-tool-chip-label">{name}</span>
        <ChevronDown className="chat-tool-chip-chevron" aria-hidden />
      </button>
    )

  // The tooltip wraps the popup's trigger, so its data-state wins on the button:
  // the open styling keys on aria-expanded, which only the popup trigger sets.
  const withTip = (node: ReactElement) =>
    variant === 'header' ? (
      <SimpleTooltip
        side="bottom"
        label={`${t('webChat.switchTitle')} · ${formatCombo(AGENT_SWITCH_KEY)}`}
      >
        {node}
      </SimpleTooltip>
    ) : (
      node
    )

  const panel = (
    <SwitcherPanel
      current={current}
      onPick={onPick}
      close={() => changeOpen(false)}
      open={open}
      session={session}
      autoFocusSearch={!coarse || byKeyboard}
    />
  )

  if (phone) {
    return (
      <Sheet open={open} onOpenChange={changeOpen}>
        {withTip(<SheetTrigger asChild>{trigger}</SheetTrigger>)}
        <SheetContent
          side="bottom"
          className="h-[min(85dvh,36rem)]"
          onOpenAutoFocus={(e) => {
            // The soft keyboard would cover half the sheet: focus the sheet, not the
            // search (unless a keyboard opened it).
            if (!coarse || byKeyboard) return
            e.preventDefault()
            ;(e.currentTarget as HTMLElement | null)?.focus()
          }}
        >
          <SheetTitle className="sr-only">{t('webChat.switchTitle')}</SheetTitle>
          <SheetDescription className="sr-only">{t('webChat.switchSearch')}</SheetDescription>
          {panel}
        </SheetContent>
      </Sheet>
    )
  }
  return (
    <PopoverPrimitive.Root open={open} onOpenChange={changeOpen}>
      {withTip(<PopoverPrimitive.Trigger asChild>{trigger}</PopoverPrimitive.Trigger>)}
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          align="start"
          sideOffset={6}
          collisionPadding={8}
          aria-label={t('webChat.switchTitle')}
          onOpenAutoFocus={(e) => {
            // Same as the sheet: a touch screen's keyboard would cover the list.
            if (!coarse || byKeyboard) return
            e.preventDefault()
            ;(e.currentTarget as HTMLElement | null)?.focus()
          }}
          className={cn(
            menuContentClass,
            'flex w-[360px] max-w-[calc(100vw-1rem)] flex-col p-0 outline-none',
            'max-h-[min(30rem,var(--radix-popover-content-available-height,30rem))]',
          )}
        >
          <OverlayLayer />
          {panel}
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  )
}

function Row({
  agent,
  current,
  lastActive,
  now,
  pending,
  onSelect,
  onNewChat,
}: {
  agent: AgentOption
  current: boolean
  pending: boolean
  lastActive: number | null
  now: number
  onSelect(): void
  onNewChat(): void
}) {
  const off = isOff(agent)
  const detail = [
    agent.id,
    agent.model,
    lastActive === null ? t('webChat.switchNoChats') : relativeAge(lastActive, now),
  ].filter(Boolean)
  return (
    <Command.Item
      value={agent.id}
      keywords={[agent.name, agent.id, agent.description ?? '', agent.model ?? '']}
      disabled={off}
      onSelect={onSelect}
      aria-current={current ? 'true' : undefined}
      data-pending={pending || undefined}
      title={agent.description}
      className={cn(
        'group/row relative flex min-h-11 cursor-pointer items-center gap-2.5 rounded-[8px] px-2.5 py-1.5 outline-none select-none',
        'transition-colors duration-[var(--duration-fast)]',
        'data-[selected=true]:bg-accent-tint data-[selected=true]:shadow-[inset_3px_0_0_var(--ring)]',
        'data-[disabled=true]:cursor-default data-[disabled=true]:opacity-50',
        'touch:min-h-12',
      )}
    >
      <span aria-hidden className="inline-flex shrink-0">
        <AgentFace id={agent.id} size={28} />
      </span>
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="flex items-baseline gap-2">
          <span className="truncate text-[0.84375rem] font-medium">{agent.name}</span>
          {off ? (
            <span className="text-small text-text-muted">{t('webChat.switchOff')}</span>
          ) : null}
        </span>
        <span className="truncate text-small text-text-muted">{detail.join(' · ')}</span>
      </span>
      {pending ? (
        <Loader2
          className="motion-status size-4 shrink-0 animate-spin text-text-muted"
          aria-hidden
        />
      ) : current ? (
        <>
          <Check className="size-4 shrink-0 text-accent" aria-hidden />
          <span className="sr-only">{t('webChat.switchCurrent')}</span>
        </>
      ) : null}
      {off || pending ? null : (
        <button
          type="button"
          tabIndex={-1}
          aria-hidden
          // Keep focus (and the arrow keys) in the search field.
          onMouseDown={(e) => e.preventDefault()}
          onClick={(e) => {
            e.stopPropagation()
            onNewChat()
          }}
          className={cn(
            'hidden shrink-0 items-center gap-1.5 rounded-[6px] border border-border bg-surface-2 px-1.5 py-0.5 text-small text-text-muted',
            'hover:border-border-strong hover:text-text',
            'group-data-[selected=true]/row:inline-flex group-hover/row:inline-flex touch:inline-flex',
          )}
        >
          {t('webChat.switchNewChat')}
          <Kbd className="max-sm:hidden">{formatCombo('mod+enter')}</Kbd>
        </button>
      )}
    </Command.Item>
  )
}

function Group({ label, children }: { label?: string; children: ReactNode }) {
  return (
    <Command.Group
      heading={label}
      className="[&_[cmdk-group-heading]]:px-2.5 [&_[cmdk-group-heading]]:pt-2 [&_[cmdk-group-heading]]:pb-1 [&_[cmdk-group-heading]]:text-label [&_[cmdk-group-heading]]:text-text-muted"
    >
      {children}
    </Command.Group>
  )
}

function SwitcherPanel({
  current,
  onPick,
  close,
  open,
  session,
  autoFocusSearch,
}: {
  current: string | null
  onPick?(agentId: string): void
  close(): void
  open: boolean
  /** The switcher's open-state counter; see AgentSwitcher. */
  session: RefObject<number>
  autoFocusSearch: boolean
}) {
  const agents = useAgents()
  const sessions = useSessionsList()
  const navigate = useNavigate()
  const rpc = useRpc()
  const write = useWriteGate()
  const hintId = useId()
  const reasonId = useId()
  const [now] = useState(() => Date.now())
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(current ?? '')
  const list = useRef<HTMLDivElement>(null)
  // The fallback lookup is asynchronous: a result may only navigate while this
  // panel is mounted and still open (the chat page is keyed by session, so
  // another chat replaces the panel).
  const [pendingId, setPendingId] = useState<string | null>(null)
  // The ticket of the last lookup. It holds up another one only while it is
  // current: one left over from before the switcher closed does not.
  const lookingUp = useRef<number | null>(null)
  // Reopened before the exit animation ended, the panel is the same one: the row
  // that was pending when it closed is not any more.
  const [wasOpen, setWasOpen] = useState(open)
  if (open !== wasOpen) {
    setWasOpen(open)
    if (open) setPendingId(null)
  }
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  const options = agents.data ?? []
  const lastActive = (id: string) => agentLastActive(sessions.rows, id)
  const { recent, all } = groupAgents(options, lastActive)

  // A new query selects the first result (cmdk); show it.
  useEffect(() => {
    if (list.current) list.current.scrollTop = 0
  }, [query])

  const choose = (id: string, fresh: boolean) => {
    const agent = options.find((a) => a.id === id)
    if (!agent || isOff(agent) || (lookingUp.current === session.current && !fresh)) return
    const newChat = `/new?agent=${encodeURIComponent(id)}`
    if (onPick) {
      close()
      return onPick(id)
    }
    if (id === current && !fresh) return close()
    if (fresh) {
      // Also while a lookup is pending: closing bumps the ticket, so its late
      // answer never navigates.
      close()
      setPendingId(null)
      return navigate(newChat)
    }
    const known = newestSessionFor(sessions.rows, id)
    if (known) {
      close()
      return navigate(sessionKeyToPath(known.key))
    }
    // Not in the loaded window: ask the gateway for this agent's own sessions.
    const ticket = session.current
    lookingUp.current = ticket
    setPendingId(id)
    fetchNewestSessionFor(rpc, id)
      .catch(() => undefined)
      .then((found) => {
        // Closed (or gone, or another agent) meanwhile: leave the user where
        // they are, and a newer lookup alone.
        if (!alive.current || session.current !== ticket) return
        close()
        navigate(found ? sessionKeyToPath(found.key) : newChat)
      })
  }

  const rows = (items: AgentOption[]) =>
    items.map((agent) => (
      <Row
        key={agent.id}
        agent={agent}
        current={agent.id === current}
        lastActive={lastActive(agent.id)}
        now={now}
        pending={agent.id === pendingId}
        onSelect={() => choose(agent.id, false)}
        onNewChat={() => choose(agent.id, true)}
      />
    ))

  const onlyOne = agents.isSuccess && options.length <= 1

  return (
    <Command
      label={t('webChat.switchTitle')}
      loop
      // Off Mac, Mod is Ctrl and cmdk's vim keys would claim Ctrl+J (next item):
      // that key closes the switcher. On Mac Mod is ⌘, so Ctrl+N/P/K move the
      // list and onKeyDown below keeps Ctrl+J as a close.
      vimBindings={isMac()}
      value={active}
      onValueChange={setActive}
      filter={(_value, search, keywords) =>
        agentMatches(
          {
            id: keywords?.[1] ?? '',
            name: keywords?.[0] ?? '',
            description: keywords?.[2],
            model: keywords?.[3],
          },
          search,
        )
          ? 1
          : 0
      }
      onKeyDown={(e) => {
        if (e.nativeEvent.isComposing) return
        if (isMac() && e.ctrlKey && !e.metaKey && !e.altKey && e.key.toLowerCase() === 'j') {
          // Ctrl is Mod here too, but vim keys are on and would take Ctrl+J as
          // "next item" before the shortcut sees it: close, as ⌘J does.
          e.preventDefault()
          close()
          return
        }
        if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
          // cmdk would run the plain Enter action; this one starts a new chat.
          e.preventDefault()
          if (active) choose(active, true)
        }
      }}
      className="flex min-h-0 flex-1 flex-col"
    >
      <div className="relative shrink-0">
        <Search
          className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-text-muted"
          aria-hidden
        />
        <Command.Input
          autoFocus={autoFocusSearch}
          value={query}
          onValueChange={setQuery}
          placeholder={t('webChat.switchSearch')}
          aria-describedby={hintId}
          autoComplete="off"
          spellCheck={false}
          className="h-11 w-full border-b border-border bg-transparent pr-14 pl-10 text-[0.875rem] outline-none placeholder:text-text-muted focus:border-ring max-md:text-base"
        />
        <Kbd className="absolute top-1/2 right-3 -translate-y-1/2 max-sm:hidden">
          {formatCombo(AGENT_SWITCH_KEY)}
        </Kbd>
      </div>
      <span id={hintId} className="sr-only">
        {`${formatCombo('mod+enter')}: ${t('webChat.switchHintNew')}`}
      </span>
      <span role="status" className="sr-only">
        {pendingId ? t('webChat.switchOpening') : ''}
      </span>
      <Command.List
        ref={list}
        className="scroll-contained min-h-0 flex-1 overflow-y-auto overscroll-contain p-1"
      >
        {agents.isPending ? (
          <div role="status" aria-label={t('webShell.agentsLoading')} className="grid gap-1 p-1">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-11 rounded-[8px]" />
            ))}
          </div>
        ) : agents.isError ? (
          <div role="alert" className="flex items-center justify-between gap-2 px-2.5 py-3">
            <span className="text-text-muted">{t('webShell.agentsFailed')}</span>
            <button
              type="button"
              className="target rounded-[6px] border border-border px-2 py-1 text-small hover:bg-surface-3"
              onClick={() => void agents.refetch()}
            >
              {t('webChat.switchRetry')}
            </button>
          </div>
        ) : (
          <>
            {query.trim() ? (
              <Command.Empty className="px-2.5 py-8 text-center text-text-muted">
                {t('webChat.switchEmpty', { query: query.trim() })}
              </Command.Empty>
            ) : null}
            {recent.length > 0 ? (
              <Group label={t('webChat.switchRecent')}>{rows(recent)}</Group>
            ) : null}
            <Group label={recent.length > 0 ? t('webChat.switchAll') : undefined}>
              {rows(all)}
            </Group>
            {onlyOne ? (
              <p className="px-2.5 py-2 text-small text-text-muted">{t('webChat.switchOnly')}</p>
            ) : null}
          </>
        )}
      </Command.List>
      <div className="shrink-0 border-t border-border p-1">
        <div className="flex items-center gap-1">
          <button
            type="button"
            aria-disabled={write.disabled || undefined}
            aria-describedby={write.reason ? reasonId : undefined}
            className="target flex min-h-8 flex-1 cursor-pointer items-center gap-2 rounded-[8px] px-2.5 text-[0.84375rem] hover:bg-surface-3 aria-disabled:cursor-not-allowed aria-disabled:opacity-50 aria-disabled:hover:bg-transparent touch:min-h-11 [&_svg]:size-4 [&_svg]:text-text-muted"
            onClick={() => {
              if (write.disabled) return
              close()
              navigate('/settings/agents?new=1')
            }}
          >
            <Plus aria-hidden />
            {t('webChat.switchNewAgent')}
          </button>
          <button
            type="button"
            className="target flex min-h-8 cursor-pointer items-center gap-2 rounded-[8px] px-2.5 text-[0.84375rem] hover:bg-surface-3 touch:min-h-11 [&_svg]:size-4 [&_svg]:text-text-muted"
            onClick={() => {
              close()
              navigate('/settings/agents')
            }}
          >
            <Settings2 aria-hidden />
            {t('webShell.agentManage')}
          </button>
        </div>
        {write.reason ? (
          <p id={reasonId} className="px-2.5 pb-1 text-small text-text-muted">
            {write.reason}
          </p>
        ) : null}
        <div
          aria-hidden
          className={cn(
            menuLabelClass,
            'flex items-center gap-3 pt-1.5 max-sm:hidden touch:hidden',
          )}
        >
          <span className="inline-flex items-center gap-1">
            <Kbd>↑</Kbd>
            <Kbd>↓</Kbd> {t('webChat.switchHintMove')}
          </span>
          <span className="inline-flex items-center gap-1">
            <Kbd>↵</Kbd> {t('webChat.switchHintOpen')}
          </span>
          <span className="inline-flex items-center gap-1">
            <Kbd>{formatCombo('mod+enter')}</Kbd> {t('webChat.switchHintNew')}
          </span>
          <span className="inline-flex items-center gap-1">
            <Kbd>{t('webChat.switchHintClose')}</Kbd>
          </span>
        </div>
      </div>
    </Command>
  )
}
