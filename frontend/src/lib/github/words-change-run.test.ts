import { describe, expect, it } from 'vitest'
import { ticketWhy } from './words'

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
