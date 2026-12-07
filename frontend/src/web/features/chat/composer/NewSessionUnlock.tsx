import { useUnlockView } from '../chat-unlock'
import { UnlockButton, UnlockChip } from './UnlockChip'

/**
 * The lock chip of the New session page (paired browser only): unlock the
 * chat before its first message, so the first turn already runs at the
 * gateway's permission mode instead of asking.
 *
 * Until the page has a session (`sessionKey` null), the chip asks the gateway
 * whether a chat of `agentId` could be unlocked from here (the terms are the
 * gateway's own, the same for every chat) and offers Unlock; `onUnlock`
 * creates the session and signs its unlock. Once there is a session, it is
 * that chat's own chip.
 */
export function NewSessionUnlock({
  agentId,
  sessionKey,
  busy,
  onUnlock,
}: {
  agentId: string | null
  sessionKey: string | null
  busy: boolean
  onUnlock: () => void
}) {
  if (sessionKey) return <UnlockChip sessionKey={sessionKey} running={false} />
  return <NotYetCreated agentId={agentId} busy={busy} onUnlock={onUnlock} />
}

/** A key no chat has: only read for the terms an unlock would have now. */
export const newSessionProbeKey = (agentId: string): string => `agent:${agentId}:webchat:~new`

function NotYetCreated({
  agentId,
  busy,
  onUnlock,
}: {
  agentId: string | null
  busy: boolean
  onUnlock: () => void
}) {
  const view = useUnlockView(agentId ? newSessionProbeKey(agentId) : '')
  if (!view?.canUnlock) return null
  return (
    <UnlockButton
      unlocked={false}
      minutes={null}
      mode={view.status.mode}
      disabled={busy}
      onClick={onUnlock}
    />
  )
}
