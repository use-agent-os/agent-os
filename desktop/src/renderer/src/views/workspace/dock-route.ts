import { canonicalSessionKey } from '@/views/chat/logic'
import { deriveMode } from '~/views/trading/desk/mode-logic'

/**
 * Whether a route is a Chat-mode session route, the one place the panel can
 * dock (`sessions/:key?` with a key that is not the desk's; `/` forwards
 * to `/sessions`). The session
 * route measures its frame after it mounts; until it has, the shell knows
 * from this that a frame is coming and shows no sheet in the meantime.
 */
export function isDockRoute(pathname: string): boolean {
  const match = /^\/(?:sessions(?:\/([^/]*))?\/?)?$/.exec(pathname)
  if (!match) return false
  const raw = match[1] ? safeDecode(match[1]) : ''
  return deriveMode(raw ? canonicalSessionKey(raw) : '') === 'chat'
}

function safeDecode(text: string): string {
  try {
    return decodeURIComponent(text)
  } catch {
    return text
  }
}
