// What a list of tickets says about each of them, and which lists are read.
import { renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { FakeWork, ticket } from '@/test/github-work'
import { providersFor } from '@/test/providers'
import { rowNote, stopEffect, threadOf } from './tickets'
import { olderOf, rowsOf, useAllTickets } from './use-tickets'
import { ticketWhy } from './words'

const HERE = 'acme/site'

describe('the name of a thread', () => {
  it('is its number in the repository that is read, and the whole of it in any other', () => {
    expect(threadOf(ticket(7), 'Acme/Site')).toBe('#7')
    expect(threadOf(ticket(7), 'acme/other')).toBe('acme/site#7')
    expect(threadOf(ticket(7), null)).toBe('acme/site#7')
  })
})

describe('what is said beside the stage', () => {
  it('is nothing while there is nothing more to say', () => {
    for (const stage of ['queued', 'running', 'replying', 'answered', 'stopped'] as const) {
      expect(rowNote(ticket(7, { stage }), HERE)).toBeNull()
    }
  })

  it('is why it needs the owner, and what to do', () => {
    const one = ticket(7, { stage: 'needs_you', stageReason: 'run_failed' })
    expect(rowNote(one, HERE)).toEqual({ stage: null, ...ticketWhy('run_failed') })
  })

  it('does not ask for a new mention in a repository that is not read', () => {
    const one = ticket(7, { stage: 'needs_you', stageReason: 'run_failed' })
    const said = rowNote(one, 'acme/other')!
    expect(said.why).toBe('The run failed')
    expect(said.todo).toBe('Its repository is not read now.')
    expect(said.setting).toBe('work.github.repo')
    // That reply is on GitHub, whatever is read.
    const posted = { ...one, stageReason: 'posted_as_other_account' }
    expect(rowNote(posted, 'acme/other')).toEqual(rowNote(posted, HERE))
  })

  it('says that a waiting ticket of another repository waits for the setting', () => {
    const said = rowNote(ticket(7, { stage: 'replying' }), 'acme/other')!
    expect(said.stage).toBe('The reply is saved and waits')
    expect(said.next).toContain('within 7 days')
    expect(said.setting).toBe('work.github.repo')
    // Read again, and it had no turn since.
    const back = ticket(7, { stage: 'queued', stageReason: 'repository_changed' })
    expect(rowNote(back, HERE)).toBeNull()
  })

  it('says why the last try to post failed, while it is tried again', () => {
    const one = ticket(7, { stage: 'replying', stageReason: 'network' })
    expect(rowNote(one, HERE)!.why).toMatch(/^The last try failed: .+ It is tried again$/)
  })
})

describe('what a stop does', () => {
  it('is said for every stage a ticket can be stopped in, and not made up for another', () => {
    const said = ['queued', 'running', 'replying', 'answered', 'needs_you'].map(stopEffect)
    expect(said.every(Boolean)).toBe(true)
    expect(new Set(said).size).toBe(said.length)
    expect(stopEffect('stopped')).toBeNull()
    expect(stopEffect('moon_phase')).toBeNull()
  })
})

describe('the lists of tickets', () => {
  it('are one read for each stage the filter shows, and always what needs the owner', async () => {
    const work = new FakeWork(new FakeRpc())
    work.tickets = [
      ticket(1, { stage: 'needs_you' }),
      ...Array.from({ length: 21 }, (_, i) => ticket(i + 2)),
    ]
    const { wrapper } = providersFor(work.rpc)
    const { result, rerender } = renderHook(({ all }) => useAllTickets('answered', all), {
      wrapper,
      initialProps: { all: false },
    })
    await waitFor(() => expect(rowsOf(Object.values(result.current))).toHaveLength(21))
    const read = () => work.rpc.callsTo('work.tickets').map(({ stage }) => stage)
    expect(read()).toEqual(['needs_you', 'answered'])
    // Twenty of twenty-one: there are older ones, in that list alone.
    expect(olderOf(Object.values(result.current))).toEqual([result.current.answered])
    rerender({ all: true })
    await waitFor(() => expect(new Set(read()).size).toBe(6))
  })
})
