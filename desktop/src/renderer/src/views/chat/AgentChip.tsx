import { ChevronDown } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useRpc } from '@/app/providers'
import { agentIdFromSessionKey } from '@/views/chat/logic'
import { t } from '~/i18n'
import { useAgents } from '~/stores/agents'
import { useSessions } from '~/stores/sessions'
import type { Box } from '~/views/flows/Floating'
import { AgentFace, AgentSwitcher, type SwitchMode } from './AgentSwitcher'
import { findAgentSession, type RegistryAgent, type SwitcherAgent } from './agent-switcher-logic'
import { agentLabel } from './home-targets'

/**
 * The session's agent in the header, and the way to another one: a button
 * that opens the agent switcher. A new chat uses NewChatTargets. `open` is
 * the parent's, so the ⌘J shortcut can open it too.
 */
export function AgentChip({
  sessionKey,
  open,
  onOpenChange,
  onSwitch,
}: {
  sessionKey: string
  open: boolean
  onOpenChange: (open: boolean) => void
  onSwitch: (agent: SwitcherAgent, mode: SwitchMode) => void
}) {
  const agents = useAgents()
  const rpc = useRpc()
  const { rows } = useSessions()
  const trigger = useRef<HTMLButtonElement>(null)
  const [anchor, setAnchor] = useState<Box | null>(null)
  // Floating closes on any press outside it, the trigger's included: the click
  // that follows must not open it again. The flag lives from the press to the
  // end of the press, wherever that is (a window listener sees a release off
  // the button too), and survives a drag off and back on the button. A window
  // blur ends it too: a press whose release is never seen must not swallow
  // the next click that has no press behind it (voice control).
  const pressedOpen = useRef(false)
  const release = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const stopWatching = useRef<(() => void) | undefined>(undefined)
  const letGo = () => {
    clearTimeout(release.current)
    pressedOpen.current = false
  }
  const watchPress = () => {
    stopWatching.current?.()
    // The click of a press that ends on the button follows its pointerup in
    // the same task; anything still held after that is not its click.
    const end = () => {
      stopWatching.current?.()
      release.current = setTimeout(letGo, 0)
    }
    const blur = () => {
      stopWatching.current?.()
      letGo()
    }
    stopWatching.current = () => {
      window.removeEventListener('pointerup', end, true)
      window.removeEventListener('pointercancel', end, true)
      window.removeEventListener('blur', blur)
      stopWatching.current = undefined
    }
    window.addEventListener('pointerup', end, true)
    window.addEventListener('pointercancel', end, true)
    window.addEventListener('blur', blur)
  }
  useEffect(
    () => () => {
      stopWatching.current?.()
      clearTimeout(release.current)
    },
    [],
  )
  const listed = rows.some((r) => r.key === sessionKey)

  // The panel hangs on the button where it is when it opens.
  useLayoutEffect(() => {
    const r = open ? trigger.current?.getBoundingClientRect() : null
    setAnchor(r ? { left: r.left, top: r.top, right: r.right, bottom: r.bottom } : null)
  }, [open])

  // The panel belongs to the chat it was opened on.
  useEffect(() => {
    onOpenChange(false)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionKey])

  // A switcher asked for before the chat is listed would pop up once it is.
  useEffect(() => {
    if (open && !listed) onOpenChange(false)
  }, [open, listed, onOpenChange])

  if (!listed) return null

  const id = agentIdFromSessionKey(sessionKey) || 'main'
  const name = agentLabel(id, agents)
  const label = t('chat.agentSwitcher.trigger').replace('{name}', name)
  return (
    <>
      <button
        ref={trigger}
        type="button"
        className="chat-target agent-chip app-no-drag"
        data-testid="chat-agent-chip"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={label}
        title={label}
        onPointerDown={() => {
          clearTimeout(release.current)
          pressedOpen.current = open
          watchPress()
        }}
        onClick={(e) => {
          // A keyboard click (detail 0) has no press before it.
          const closedByPress = e.detail > 0 && pressedOpen.current
          pressedOpen.current = false
          onOpenChange(closedByPress ? false : !open)
        }}
      >
        <AgentFace id={id} size={16} />
        <span className="chat-target__name">{name}</span>
        <ChevronDown
          className="agent-chip__chevron size-3 opacity-60"
          strokeWidth={2}
          aria-hidden
        />
      </button>
      {open && anchor ? (
        <AgentSwitcher
          anchor={anchor}
          currentId={id}
          registry={agents as RegistryAgent[]}
          rows={rows}
          lookup={(agentId) => findAgentSession(rpc, agentId)}
          onSwitch={onSwitch}
          onClose={(restoreFocus) => {
            onOpenChange(false)
            if (restoreFocus) trigger.current?.focus()
          }}
        />
      ) : null}
    </>
  )
}

/**
 * ⌘J on the keyless home: there is no header chip, so the switcher hangs on
 * the home's own agent button (NewChatTargets, unchanged) and picks the
 * agent the first send goes to.
 */
export function HomeAgentSwitcher({
  agentId,
  onClose,
  onPick,
}: {
  agentId: string
  onClose: () => void
  onPick: (agentId: string) => void
}) {
  const agents = useAgents()
  const { rows } = useSessions()
  const [anchor] = useState<Box | null>(() => {
    const el = document.querySelector('.chat-home-targets .chat-target')
    const r = el?.getBoundingClientRect()
    return r ? { left: r.left, top: r.top, right: r.right, bottom: r.bottom } : null
  })
  if (!anchor) return null
  return (
    <AgentSwitcher
      anchor={anchor}
      currentId={agentId}
      registry={agents as RegistryAgent[]}
      rows={rows}
      onSwitch={(agent) => onPick(agent.id)}
      onClose={(restoreFocus) => {
        onClose()
        if (restoreFocus)
          document.querySelector<HTMLElement>('.chat-home-targets .chat-target')?.focus()
      }}
    />
  )
}
