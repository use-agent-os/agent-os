import { Bot } from 'lucide-react'
import { agentIdFromSessionKey } from '@/views/chat/logic'
import { t } from '~/i18n'
import { useAgents } from '~/stores/projects'
import { useSessions } from '~/stores/sessions'
import { agentLabel } from './home-targets'

/**
 * Who answers this chat, as a chip beside the project chip among the chat's
 * session actions. The agent is part of the session key, so it never changes
 * for a chat: the chip only reads, it has no menu. Like the project chip it is
 * there only for a session the gateway already knows; before the first send
 * the home's own agent chip (NewChatTargets) says who will answer.
 */
export function AgentChip({ sessionKey }: { sessionKey: string }) {
  const agents = useAgents()
  const { rows } = useSessions()
  if (!rows.some((r) => r.key === sessionKey)) return null

  const id = agentIdFromSessionKey(sessionKey) || 'main'
  const name = agentLabel(id, agents)
  const label = `${t('chat.home.agent')}: ${name}`
  return (
    <span className="proj-chip agent-chip app-no-drag" data-testid="chat-agent-chip" title={label}>
      <Bot className="size-3.5" strokeWidth={1.75} aria-hidden />
      <span className="sr-only">{t('chat.home.agent')}: </span>
      <span className="proj-chip__name">{name}</span>
    </span>
  )
}
