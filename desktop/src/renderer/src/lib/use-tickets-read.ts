import { readState, useAttentionReads, type ReadState } from '@/lib/attention-reads'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { useConnection } from '@/stores/connection'
import { useGitHubOffered } from '~/views/github/use-github-sync'

/**
 * Whether the gateway has answered for the GitHub tickets on the connection there is
 * now. Only then may anything say that nothing needs the owner. A gateway without
 * GitHub work is not asked, and nothing is missing there.
 */
export function useTicketsRead(): ReadState {
  const offered = useGitHubOffered()
  const connected = useConnection((s) => s.state === 'connected')
  const read = useAttentionReads((s) => s.github)
  const connectedAt = useRuntimeSignals((s) => s.connectedAt)
  if (!offered) return 'answered'
  return connected ? readState(read, connectedAt) : 'pending'
}
