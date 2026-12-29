// The passkey sheet's words for a decision on a change of the code (`work.change.*`).
import { describe, expect, it } from 'vitest'
import { describeRequest } from './sign-terms'

const commit = 'c'.repeat(40)
const approvalDigest = 'd'.repeat(64)
const approve = { ticketId: 't1', attempt: 2, commit, approvalDigest }

describe('a decision on a change', () => {
  it('names the ticket, the commit and the digest that is approved', () => {
    const said = describeRequest('work.change.approve', approve, null)
    expect(said).toMatchObject({ ok: true, reason: 'publish change 2 of the GitHub ticket t1' })
    const lines = said.ok ? said.lines.join('\n') : ''
    expect(lines).toContain('draft pull request')
    expect(lines).toContain(commit)
    expect(lines).toContain(approvalDigest)
  })

  it('has no words for an approval that is not whole, and shows whatever else it carries', () => {
    for (const wrong of [
      { ticketId: '' },
      { attempt: 0 },
      { attempt: '2' },
      { commit: 'main' },
      { approvalDigest: 'x' },
    ]) {
      expect(describeRequest('work.change.approve', { ...approve, ...wrong }, null)).toEqual({
        ok: false,
        reason: 'unsupported',
      })
    }
    const more = describeRequest('work.change.approve', { ...approve, force: true }, null)
    expect(more.ok && more.lines.at(-1)).toBe('force = true')
  })

  it('claims nothing about a push that the request does not say', () => {
    const note = { ticketId: 't1', attempt: 1, note: 'shorter' }
    const said = describeRequest('work.change.revise', note, null)
    const lines = said.ok ? said.lines.join('\n') : ''
    expect(lines).toContain('If its commit was pushed already, it stays public')
    expect(lines).not.toContain('not published')
  })

  it('shows a note whole, with nothing hidden in it', () => {
    const note = `shorter\u202e${'\xe4'.repeat(3_000)}`
    const said = describeRequest('work.change.revise', { ticketId: 't1', attempt: 1, note }, null)
    const lines = said.ok ? said.lines.join('\n') : ''
    expect(lines).toContain('shorter\\u202e')
    expect(lines.match(/\\u00e4/g)).toHaveLength(3_000)
    const empty = { ticketId: 't1', attempt: 1, note: '  ' }
    expect(describeRequest('work.change.revise', empty, null).ok).toBe(false)
  })
})
