import { describe, expect, it } from 'vitest'
import { initialTranscript, reduce } from './reducer'

function fold(result: string, isError = false) {
  let state = initialTranscript()
  state = reduce(state, { type: 'optimisticSend', text: 'set it up', idempotencyKey: 'k', at: 1 })
  state = reduce(state, { type: 'sendAccepted', idempotencyKey: 'k' })
  const events: [string, Record<string, unknown>][] = [
    ['tool_use_start', { tool_use_id: 'p1', tool_name: 'propose_setup' }],
    [
      'tool_result',
      { tool_use_id: 'p1', tool_name: 'propose_setup', result, is_error: isError, arguments: {} },
    ],
    ['done', { text: '', outcome: { kind: 'completed' }, state: 'done' }],
  ]
  let at = 10
  for (const [name, payload] of events)
    state = reduce(state, {
      type: 'event',
      name: `session.event.${name}`,
      payload: { session_key: 'agent:main:web-1', epoch: 0, ...payload },
      at: at++,
    })
  return state.turns[0]!.items.map((i) => (i.kind === 'setup' ? `setup:${i.proposalId}` : i.kind))
}

describe('propose_setup in the transcript', () => {
  it('adds a setup card that names the proposal the tool filed', () => {
    const result = JSON.stringify({ proposal_id: 'sp_ab12', status: 'pending' })
    expect(fold(result)).toEqual(['toolCall', 'setup:sp_ab12'])
  })

  it('adds nothing for a refused call or a result without a proposal id', () => {
    expect(fold('refused', true)).toEqual(['toolCall'])
    expect(fold(JSON.stringify({ status: 'pending' }))).toEqual(['toolCall'])
  })
})
