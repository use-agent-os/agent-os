// The passkey sheet's words for a learning decision (`learning.preferences.update`).
import { describe, expect, it } from 'vitest'
import { describeRequest } from './sign-terms'

const M = 'learning.preferences.update'
const base = { confirmed: true, revision: 'r1' }

describe('a learning decision', () => {
  it('words turning learning on, turning it off and clearing it', () => {
    expect(describeRequest(M, { action: 'enable', ...base }, null)).toEqual({
      ok: true,
      reason: 'turn on learning from your conversations on your AgentOS gateway',
      lines: [
        'Turn on learning: the gateway starts noting habits that repeat across your own conversations.',
        'Nothing new it learns reaches an agent until you accept it.',
        // Review (#4470): re-enabling reactivates what was accepted before.
        'Preferences you accepted earlier and did not revoke apply again at once.',
      ],
    })
    expect(describeRequest(M, { action: 'disable', ...base }, null)).toEqual({
      ok: true,
      reason: 'turn off learning on your AgentOS gateway and delete its waiting suggestions',
      lines: [
        'Turn off learning: the gateway stops noting new habits.',
        'Delete every suggestion waiting for review and the progress toward new ones; turning learning back on starts counting from zero.',
        'Accepted preferences are kept, but agents stop using them while learning is off.',
      ],
    })
    expect(describeRequest(M, { action: 'clear', ...base }, null)).toEqual({
      ok: true,
      reason: 'delete everything learning recorded on your AgentOS gateway',
      lines: [
        'Delete every suggestion, accepted preference and dismissed pattern that learning recorded.',
      ],
    })
  })

  it('names the suggestion a decision is about', () => {
    expect(describeRequest(M, { action: 'accept', id: 'p1', ...base }, null)).toEqual({
      ok: true,
      reason: 'accept the learned suggestion p1',
      lines: [
        "Accept the learned suggestion p1: its text, as reviewed, reaches that agent's context on your own turns.",
        'A correction replaces the preference it names.',
      ],
    })
    expect(describeRequest(M, { action: 'dismiss', id: 'p1', ...base }, null)).toEqual({
      ok: true,
      reason: 'dismiss the learned suggestion p1',
      lines: ['Dismiss the learned suggestion p1: it is not suggested again.'],
    })
    expect(describeRequest(M, { action: 'revoke', id: 'a1', ...base }, null)).toEqual({
      ok: true,
      reason: 'revoke the learned preference a1',
      lines: [
        'Revoke the learned preference a1: it no longer reaches the agent.',
        'A correction waiting to replace it, if any, is removed too.',
      ],
    })
    expect(
      describeRequest(M, { action: 'edit', id: 'w1', variant: 'search>summarize', ...base }, null),
    ).toEqual({
      ok: true,
      reason: 'change the learned suggestion w1',
      lines: ['Change the learned suggestion w1 to the variant "search>summarize".'],
    })
  })

  it('shows whatever else the request carries', () => {
    const extra = describeRequest(M, { action: 'enable', id: 'x', ...base }, null)
    expect(extra.ok && extra.lines.slice(3)).toEqual(['Also in the request:', 'id = "x"'])
  })

  it('has no words for a decision that is not one', () => {
    for (const params of [
      { action: 'install', ...base },
      { action: 'enable', revision: 'r1' },
      { action: 'enable', confirmed: 'yes', revision: 'r1' },
      { action: 'enable', confirmed: true },
      { action: 'accept', ...base },
      { action: 'accept', id: '', ...base },
      { action: 'edit', id: 'p1', ...base },
      { action: 'edit', id: 'p1', variant: 7, ...base },
    ])
      expect(describeRequest(M, params, null), JSON.stringify(params)).toEqual({
        ok: false,
        reason: 'unsupported',
      })
  })
})
