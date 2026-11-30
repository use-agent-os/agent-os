// A proposal as the gateway's `setup.proposals.*` views it, for the card tests.
import type { SetupProposal } from '@/lib/setup-proposals-store'

export const NOW = 1_796_060_000_000

/** "Create a research team and route a Telegram group to it", pending, 30 minutes left. */
export function makeProposal(overrides: Partial<SetupProposal> = {}): SetupProposal {
  return {
    id: 'sp_demo0001',
    status: 'pending',
    summary: 'Set up a research team and route the work group to it',
    operations: [
      { op: 'team.create', prefix: 'research' },
      {
        op: 'binding.add',
        agent_id: 'research-coordinator',
        match: { channel: 'telegram', peer_kind: 'group', peer_id: '-100123' },
      },
    ],
    changes: [
      {
        path: 'agents.research-coordinator',
        before: null,
        after: {
          id: 'research-coordinator',
          name: 'Chief of staff',
          enabled: true,
          model: null,
          subagents: { allow_agents: ['research-researcher'], delegation_mode: 'prefer' },
        },
      },
      {
        path: 'bindings.telegram group=-100123',
        before: { agent_id: 'main', match: { channel: 'telegram', peer_id: '-100123' } },
        after: {
          agent_id: 'research-coordinator',
          match: { channel: 'telegram', peer_id: '-100123' },
        },
      },
    ],
    risks: ['moves telegram group=-100123 from main to research-coordinator'],
    affected: { agents: ['research-coordinator', 'research-researcher'], channels: ['telegram'] },
    requester: { agentId: 'main', sessionKey: 'agent:main:web-1', callerKind: 'agent' },
    baseRevision: 'sha256:abc',
    contentHash: 'hash-1',
    createdAt: NOW,
    expiresAt: NOW + 30 * 60 * 1000,
    decidedAt: null,
    decidedBy: null,
    result: { warnings: [] },
    ...overrides,
  }
}
