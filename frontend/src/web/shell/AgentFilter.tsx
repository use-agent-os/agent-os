import { Bot, Check, Settings2 } from 'lucide-react'
import { lazy, Suspense, useRef, type RefObject } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webShell'
import { Button } from '@/web/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/web/components/ui/dropdown-menu'
import { SimpleTooltip } from '@/web/components/ui/tooltip'
import { focusMain, useMenuNavigate } from './phone-page'
import { useAgents } from './session-data'
import { useShell } from './shell-store'

// Kept out of the first load, like the avatars of the rows (SessionList.tsx).
const SubagentAvatar = lazy(async () => ({
  default: (await import('@/web/features/chat/panels/session/SubagentAvatar')).SubagentAvatar,
}))

/** An agent's face as in the chat's switcher, or the icon for all of them. */
function Face({ id }: { id: string | null }) {
  return (
    <span aria-hidden className="grid size-5 shrink-0 place-items-center">
      {id === null ? (
        <Bot />
      ) : id === 'main' ? (
        <span className="shell-brand-mark" />
      ) : (
        <Suspense fallback={null}>
          <SubagentAvatar seed={`agent:${id}`} size={20} className="size-5!" />
        </Suspense>
      )}
    </span>
  )
}

/** No agent has an empty id. */
const ALL = ''

/**
 * The filter by agent, beside the list's text filter. New session preselects the
 * same agent. With one agent there is nothing to filter, and no button.
 */
export function AgentFilter({ field }: { field: RefObject<HTMLInputElement | null> }) {
  const agents = useAgents()
  const chosen = useShell((s) => s.filters.agent)
  const setFilters = useShell((s) => s.setFilters)
  const navigate = useMenuNavigate()
  const trigger = useRef<HTMLButtonElement>(null)
  const leaving = useRef(false)
  const returning = useRef(false)
  if (chosen === null && agents.data && agents.data.length < 2) return null
  const name = agents.data?.find((agent) => agent.id === chosen)?.name ?? chosen
  const label = name ? t('webShell.agentFilterOn', { agent: name }) : t('webShell.agentFilter')

  const choice = (id: string | null, text: string) => (
    <DropdownMenuRadioItem key={id ?? ALL} value={id ?? ALL}>
      <Face id={id} />
      <span className="min-w-0 flex-1 truncate">{text}</span>
      {chosen === id ? <Check className="text-accent!" aria-hidden /> : null}
    </DropdownMenuRadioItem>
  )

  return (
    <DropdownMenu>
      <SimpleTooltip label={label}>
        <DropdownMenuTrigger asChild>
          <Button
            ref={trigger}
            variant="ghost"
            size="icon"
            aria-label={label}
            data-on={chosen !== null || undefined}
            className="agent-filter"
            // The name is for who comes here: not over the list once one is chosen.
            onFocus={(event) => returning.current && event.preventDefault()}
          >
            <Face id={chosen} />
          </Button>
        </DropdownMenuTrigger>
      </SimpleTooltip>
      <DropdownMenuContent
        align="end"
        sideOffset={8}
        collisionPadding={8}
        className="chat-menu max-w-72 min-w-56"
        onCloseAutoFocus={(event) => {
          // The button goes: the pane steps aside in Settings, and after All agents
          // there may be only one left.
          if (trigger.current && !leaving.current) {
            returning.current = true
            queueMicrotask(() => (returning.current = false))
            return
          }
          event.preventDefault()
          if (leaving.current) focusMain()
          else field.current?.focus()
          leaving.current = false
        }}
      >
        <DropdownMenuLabel>{t('webShell.agentFilter')}</DropdownMenuLabel>
        <DropdownMenuRadioGroup
          aria-label={t('webShell.agentFilter')}
          value={chosen ?? ALL}
          onValueChange={(id) => setFilters({ agent: id || null })}
        >
          {choice(null, t('webShell.agentFilterAll'))}
          {agents.isPending ? (
            <DropdownMenuItem disabled>{t('webShell.agentsLoading')}</DropdownMenuItem>
          ) : agents.isError ? (
            <DropdownMenuItem disabled>{t('webShell.agentsFailed')}</DropdownMenuItem>
          ) : (
            agents.data.map((agent) => choice(agent.id, agent.name))
          )}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          onSelect={() => {
            leaving.current = true
            navigate('/settings/agents')
          }}
        >
          <span aria-hidden className="grid size-5 shrink-0 place-items-center">
            <Settings2 />
          </span>
          {t('webShell.agentManage')}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
