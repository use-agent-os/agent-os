import { describe, expect, it } from 'vitest'
import { foldHistory, initialTranscript, reduce } from './reducer'
import type { HistoryRow, TranscriptState } from './types'

const ENVELOPE = {
  v: 1,
  kind: 'inter_session',
  message_kind: 'notify',
  source_session_key: 'agent:ops:main',
  source_agent_id: 'ops',
}

function event(state: TranscriptState, kind: string, payload: Record<string, unknown>, at: number) {
  return reduce(state, { type: 'event', name: `session.event.${kind}`, payload, at })
}

describe('a message another session sent', () => {
  it('is marked as the peer`s in history', () => {
    const rows: HistoryRow[] = [
      {
        message_id: 'u1',
        role: 'user',
        text: 'check the build',
        provenance_kind: 'inter_session',
        provenance_envelope: ENVELOPE,
      },
      { message_id: 'a1', role: 'assistant', text: 'done' },
      { message_id: 'u2', role: 'user', text: 'thanks' },
    ]

    const [fromPeer, typed] = foldHistory(rows, [])

    expect(fromPeer!.userMessage).toMatchObject({
      text: 'check the build',
      peer: { sessionKey: 'agent:ops:main', agentId: 'ops', messageKind: 'notify' },
    })
    expect(typed!.userMessage?.peer).toBeUndefined()
  })

  it('is still marked on a row written before the envelope', () => {
    const [turn] = foldHistory(
      [
        {
          message_id: 'u1',
          role: 'user',
          text: 'hi',
          provenance_kind: 'inter_session',
          provenance_source_session_key: 'agent:ops:main',
        },
      ],
      [],
    )

    expect(turn!.userMessage?.peer).toEqual({
      sessionKey: 'agent:ops:main',
      agentId: null,
      messageKind: 'notify',
    })
  })

  it('opens a live turn that shows the message', () => {
    let state = event(
      initialTranscript(),
      'peer_message',
      { text: 'check the build', envelope: ENVELOPE, run_id: 'task-1' },
      1000,
    )
    state = event(state, 'text_delta', { text: 'on it' }, 1500)

    expect(state.turns).toHaveLength(1)
    const [turn] = state.turns
    expect(turn!.status).toBe('live')
    expect(turn!.runId).toBe('task-1')
    expect(turn!.userMessage).toMatchObject({
      text: 'check the build',
      peer: { sessionKey: 'agent:ops:main' },
    })
    expect(turn!.items.map((i) => i.kind)).toEqual(['text'])
  })

  it('gives its message to a turn that started a frame earlier', () => {
    let state = event(
      initialTranscript(),
      'state_change',
      { from_state: 'idle', to_state: 'thinking' },
      1000,
    )
    state = event(state, 'peer_message', { text: 'hi', envelope: ENVELOPE }, 1100)

    expect(state.turns).toHaveLength(1)
    expect(state.turns[0]!.userMessage?.peer?.sessionKey).toBe('agent:ops:main')
  })

  it('does not take over a turn that already has a message or output', () => {
    let state = reduce(initialTranscript(), {
      type: 'optimisticSend',
      text: 'mine',
      idempotencyKey: 'k1',
      at: 1000,
    })
    state = reduce(state, { type: 'sendAccepted', idempotencyKey: 'k1' })
    state = event(state, 'peer_message', { text: 'theirs', envelope: ENVELOPE }, 1100)

    expect(state.turns).toHaveLength(1)
    expect(state.turns[0]!.userMessage).toMatchObject({ text: 'mine' })
    expect(state.turns[0]!.userMessage?.peer).toBeUndefined()
  })

  it('ignores a frame without an envelope it can read', () => {
    const state = event(initialTranscript(), 'peer_message', { text: 'hi', envelope: null }, 1000)

    expect(state.turns).toHaveLength(0)
  })

  it('is replaced by its history row once the turn is over', () => {
    let state = event(
      initialTranscript(),
      'peer_message',
      { text: 'check the build', envelope: ENVELOPE },
      1000,
    )
    state = event(state, 'text_delta', { text: 'done' }, 1200)
    state = event(state, 'done', { text: 'done' }, 1300)
    state = reduce(state, {
      type: 'historyPage',
      mode: 'replace',
      page: {
        messages: [
          {
            message_id: 'u1',
            role: 'user',
            text: 'check the build',
            provenance_kind: 'inter_session',
            provenance_envelope: ENVELOPE,
          },
          { message_id: 'a1', role: 'assistant', text: 'done' },
        ],
      },
    })

    expect(state.turns).toHaveLength(1)
    expect(state.turns[0]!.id).toBe('h:u1')
    expect(state.turns[0]!.userMessage?.peer?.sessionKey).toBe('agent:ops:main')
  })
})
