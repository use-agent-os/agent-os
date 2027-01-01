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
  const { github, held } = useAttentionReads()
  const connectedAt = useRuntimeSignals((s) => s.connectedAt)
  if (!offered) return 'answered'
  if (!connected) return 'pending'
  // The tickets that need the owner, and whether others wait for the owner's setup.
  const states = [github, held].map((read) => readState(read, connectedAt))
  return states.find((s) => s === 'failed') ?? states.find((s) => s === 'pending') ?? 'answered'
}
