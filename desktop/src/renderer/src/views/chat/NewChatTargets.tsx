import { Bot, ChevronDown, Settings2 } from 'lucide-react'
import { useCallback, useState } from 'react'
import { Menu, MenuHeading, MenuItem, MenuSep } from '~/components/menu/PopMenu'
import { t } from '~/i18n'
import { useAgents } from '~/stores/agents'
import { useUi } from '~/stores/ui'
import { agentLabel } from './home-targets'

export function NewChatTargets({
  agentId,
  onAgent,
}: {
  agentId: string
  onAgent: (agentId: string) => void
}) {
  const agents = useAgents()
  const openSettings = useUi((s) => s.openSettings)
  const [open, setOpen] = useState(false)
  const close = useCallback(() => setOpen(false), [])

  const agentName = agentLabel(agentId, agents)
  // The chat's agent stays listed even when the registry has not answered yet.
  const listed = agents.some((a) => a.id === agentId) ? agents : [{ id: agentId }, ...agents]

  return (
    <div className="chat-home-targets" role="group" aria-label={t('chat.home.targets')}>
      <div className="chat-target__anchor">
        <button
          type="button"
          className="chat-target app-no-drag"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-label={`${t('chat.home.agent')}: ${agentName}`}
          title={t('chat.home.agent.title')}
          onClick={() => setOpen((v) => !v)}
        >
          <Bot className="size-3.5" strokeWidth={1.75} aria-hidden />
          <span className="chat-target__name">{agentName}</span>
          <ChevronDown className="size-3 opacity-60" strokeWidth={2} aria-hidden />
        </button>
        {open ? (
          <Menu onClose={close} label={t('chat.home.agent')} align="start" side="top">
            <MenuHeading>{t('chat.home.agent')}</MenuHeading>
            {listed.map((a) => {
              const id = String(a.id)
              return (
                <MenuItem
                  key={id}
                  role="menuitemradio"
                  checked={id === agentId}
                  label={a.name || id}
                  aside={a.name && a.name.toLowerCase() !== id.toLowerCase() ? id : undefined}
                  onSelect={() => {
                    if (id !== agentId) onAgent(id)
                  }}
                />
              )
            })}
            <MenuSep />
            <MenuItem
              icon={Settings2}
              label={t('chat.home.agent.manage')}
              onSelect={() => openSettings('agents')}
            />
          </Menu>
        ) : null}
      </div>
    </div>
  )
}
