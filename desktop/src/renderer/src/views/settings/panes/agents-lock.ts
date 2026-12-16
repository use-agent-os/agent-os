import { useOperatorStanding } from '@/lib/operator-standing'
import { useDeviceAccess } from '~/stores/device-access'

/**
 * The agent registry is the gateway owner's: a window that proved no owner,
 * or is still waiting to be paired, reads it and cannot change it. The
 * Agents pane and the chat's agent switcher ask the same question here.
 * (The pane adds a refusal it has seen itself, which only it knows.)
 */
export function useAgentsLock(): boolean {
  const unproved = useOperatorStanding((s) => s.known && !s.proved)
  const pairing = useDeviceAccess((s) => s.enroll)
  return unproved || pairing
}
