import { Bot } from 'lucide-react'
import { agentIdFromSessionKey } from '@/views/chat/logic'
import { t } from '~/i18n'
import { useAgents } from '~/stores/agents'
import { useSessions } from '~/stores/sessions'
import { agentLabel } from './home-targets'

/**
 * Show the session's agent after the first send. A new chat uses NewChatTargets.
 */
export function AgentChip({ sessionKey }: { sessionKey: string }) {
  const agents = useAgents()
  const { rows } = useSessions()
  if (!rows.some((r) => r.key === sessionKey)) return null

  const id = agentIdFromSessionKey(sessionKey) || 'main'
  const name = agentLabel(id, agents)
  const label = `${t('chat.home.agent')}: ${name}`
  return (
    <span
      className="chat-target agent-chip app-no-drag"
      data-testid="chat-agent-chip"
      title={label}
    >
      <Bot className="size-3.5" strokeWidth={1.75} aria-hidden />
      <span className="sr-only">{t('chat.home.agent')}: </span>
      <span className="chat-target__name">{name}</span>
    </span>
  )
}
