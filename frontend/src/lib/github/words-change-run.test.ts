import { describe, expect, it } from 'vitest'
import { errorText, replyTrouble, ticketWhy } from './words'

describe('how a run that writes a change ended', () => {
  it('says of a version that was put back that nobody has to ask again', () => {
    const { why, todo, next } = ticketWhy('change_put_back')
    expect(why).toContain('starts again by itself')
    expect(next).toContain('Nobody has to ask again')
    expect(todo).toBeNull()
    // What is said after three times is said of nothing else.
    expect(why).not.toContain('three times')
  })

  it('points to the log for a change that failed, and to the session for an answer', () => {
    const { next } = ticketWhy('run_failed')
    expect(next).toContain('If it was to change code, the gateway log has the reason')
    expect(next).toContain('work.change_failed')
    expect(next).toContain('If it was to answer, its session shows how far it got')
  })

  it('names no time limit, as an answer and a change have their own', () => {
    expect(ticketWhy('timed_out').why).not.toMatch(/\d/)
  })

  it('says how to start over when the commit is gone', () => {
    const { todo, next } = ticketWhy('change_commit_gone')
    for (const text of [todo, next]) expect(text).toMatch(/stop the ticket, then ask again/i)
  })
})

describe('why an approved change is not published', () => {
  it('sends nobody to approve again what can never be published', () => {
    for (const reason of ['publish_not_as_approved', 'change_commit_gone']) {
      const { next } = ticketWhy(reason)
      expect(next).not.toContain('decide again')
      // Either can end a publication whose commit was pushed before.
      expect(next).toMatch(/pushed already, it stays public/)
    }
    expect(ticketWhy('publish_not_as_approved').next).toContain('Approving it again does not help')
  })

  it.each(['publish_pull_closed', 'publish_branch_moved'])(
    'leads on where no other version of the ticket can be published: %s',
    (reason) => {
      const { todo, next } = ticketWhy(reason)
      expect(next).not.toContain('decide again')
      expect(next).toContain('If its commit was pushed already, it stays public')
      for (const text of [todo, next]) expect(text).toMatch(/stop the ticket.* ask again/i)
      expect(next).toContain('opens a new ticket')
    },
  )

  it('tells a closed pull request from a merged one', () => {
    const { why, todo, next } = ticketWhy('publish_pull_closed')
    // Also said of a run that never started, before anything was approved.
    expect(why).not.toContain('Publishing failed')
    for (const text of [todo, next]) expect(text).toMatch(/open it again/i)
    expect(next).toContain('If it was merged, stop the ticket')
  })

  it('names the scope a refused workflow file needs, and how to get it', () => {
    const { why, next } = ticketWhy('publish_workflow_refused')
    expect(why).toContain('scope workflow')
    expect(next).toContain('gh auth login --scopes workflow')
    expect(next).toContain('one the repository changed since it was forked')
  })

  it('names the log for an error nobody expected', () => {
    expect(errorText('publish_error').fix).toContain('under turn_outbox.delivery_failed')
  })

  it('has a text for a push that is tried again', () => {
    expect(replyTrouble('push_failed')).toBe('The commit could not be pushed to GitHub')
  })
})
