// What a list of tickets says about each of them, and which lists are read.
import { renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { FakeWork, status, ticket } from '@/test/github-work'
import { providersFor } from '@/test/providers'
import { isHeld } from './hold'
import {
  changesWait,
  heldWhy,
  listNote,
  nextStep,
  rowNote,
  stageOf,
  stopEffect,
  threadOf,
} from './tickets'
import { olderOf, rowsOf, useAllTickets } from './use-tickets'
import { useHeldChanges } from './use-work'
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

describe('a failed answer while changes are held', () => {
  const one = (extra = {}) => ticket(7, { stage: 'needs_you', stageReason: 'run_failed', ...extra })
  const beside = 'it goes on by itself once changes are not held any more'

  it('says that a change of its thread goes on by itself', () => {
    for (const stageReason of ['run_failed', 'no_answer', 'interrupted', 'reply_thread_locked']) {
      expect(nextStep(one({ stageReason }), HERE, true)).toContain(beside)
      expect(nextStep(one({ stageReason }), HERE)).not.toContain(beside)
    }
  })

  it('says nothing of it where none can wait, or where the change itself is what failed', () => {
    for (const other of [
      one({ isPull: true }),
      one({ stageReason: 'change_ready' }),
      one({ stageReason: 'no_change' }),
      one({ stageReason: 'sender_not_allowed' }),
      one({ stage: 'queued', stageReason: 'change_held' }),
    ])
      expect(nextStep(other, HERE, true)).not.toContain('If a change was asked for')
    expect(nextStep(one(), 'acme/other', true)).not.toContain(beside)
    expect(nextStep(ticket(7), HERE, true)).toBeNull()
  })

  it.each(['run_failed', 'timed_out', 'interrupted'])(
    'does not let the owner wait for a change whose own run ended with %s',
    (stageReason) => {
      const ran = (attempt: number) =>
        one({ stageReason, attempt, change: { attempt: 2, state: 'failed' } })
      expect(nextStep(ran(2), HERE, true)).toBe(nextStep(ran(2), HERE))
      // A run after it was for a question again.
      expect(nextStep(ran(3), HERE, true)).toContain(beside)
    },
  )

  it('says so of a published change whose reply failed, as a later request may wait', () => {
    const change = { attempt: 1, state: 'published' as const }
    const published = one({ stageReason: 'reply_thread_locked', attempt: 1, change })
    expect(nextStep(published, HERE, true)).toContain(beside)
  })

  it('knows held changes from a gateway that takes none', () => {
    const change = (state: 'off' | 'blocked' | 'ready', reason: string | null) =>
      changesWait(status({ change: { state, reason } }))
    expect(change('blocked', 'cannot_confine')).toBe(true)
    expect(change('blocked', 'not_available')).toBe(false)
    expect(change('off', 'disabled')).toBe(false)
    expect(change('ready', null)).toBe(false)
    expect(changesWait(undefined)).toBe(false)
  })
})

describe('a change that waits because changes are held', () => {
  const held = (reason: string, more = {}) =>
    status({ change: { state: reason === 'disabled' ? 'off' : 'blocked', reason }, ...more })
  const queued = ticket(7, { stage: 'queued', stageReason: 'change_held' })
  const approved = ticket(7, { stage: 'replying', change: { attempt: 1, state: 'approved' } })

  it('says why, on the ticket that waits for a run and on one that waits to be published', () => {
    for (const one of [queued, approved]) {
      const confine = heldWhy(one, held('cannot_confine'))!
      expect(confine.title).toBe('This machine cannot close the check off from the rest of it')
      // All that is needed: a container and a system service have the first two.
      for (const needed of ['Linux', 'bubblewrap (bwrap)', 'your own user session with systemd'])
        expect(confine.fix).toContain(needed)
      expect(confine.setting).toBeNull()
      expect(heldWhy(one, held('check_command_missing'))?.setting).toBe('work.change.check_command')
      expect(heldWhy(one, held('disabled'))?.setting).toBe('work.change.enabled')
      // GitHub's names ignore letter case, and the config has what the owner typed.
      expect(heldWhy(one, held('disabled', { repo: 'ACME/Site' }))).not.toBeNull()
    }
    // What is in the way of bubblewrap stands in no text here: the log has it.
    const { fix } = heldWhy(queued, held('cannot_confine'))!
    expect(fix).toContain('The gateway log says what is in the way, under work.changes_held')
  })

  it.each([null, 'unreachable', 'not_signed_in (HTTP 401)', 'publish_error'])(
    'says of an approved one that it waits, and nothing of the last try: %s',
    (stageReason) => {
      const one = { ...approved, stageReason }
      const all = { state: 'blocked', reason: 'safe_mode' } as const
      const hold = held('disabled')
      for (const now of [hold, { ...hold, ...all, change: all }]) {
        expect(isHeld(one, now)).toBe(true)
        expect(rowNote(one, HERE, true)).toBeNull()
        expect(stageOf(one, true)).toBe('The approved change waits')
        // Nothing ends while all of GitHub work is held, so it does not say when it does.
        const next = nextStep(one, HERE, changesWait(now), true)
        expect(next).toBe(
          'Publishing waits until changes are not held any more. If that takes more than 7 days from your approval, you decide again.',
        )
      }
      expect(isHeld(one, status({ change: { state: 'ready', reason: null } }))).toBe(false)
      expect(isHeld(one, undefined)).toBe(false)
    },
  )

  it('names the reason on the closed row; the opened one has it in full below', () => {
    const now = held('check_command_missing')
    const why = 'Held: No check is set up for a change'
    expect(listNote(queued, HERE, now, false)).toEqual({ stage: 'Waiting for a run', why })
    expect(listNote(approved, HERE, now, false)).toEqual({
      stage: 'The approved change waits',
      why,
    })
    expect(listNote(queued, HERE, held('disabled'), false)!.why).toBe(
      'Held: Changing code on request is turned off',
    )
    for (const one of [queued, approved])
      expect(listNote(one, HERE, now, true)).toEqual(rowNote(one, HERE, true))
    // All of GitHub work is held: the page says why, above the tickets.
    const all = { state: 'held', reason: 'safe_mode', change: now.change } as const
    expect(listNote(queued, HERE, status(all), false)).toEqual(rowNote(queued, HERE, true))
    const failed = ticket(7, { stage: 'needs_you', stageReason: 'run_failed' })
    expect(listNote(failed, HERE, now, false)).toEqual(rowNote(failed, HERE))
  })

  it('says nothing where no change waits, or something else is in the way', () => {
    const { change } = held('cannot_confine')
    expect(heldWhy(queued, undefined)).toBeNull()
    const ready = { change: { state: 'ready', reason: null } } as const
    expect(heldWhy(queued, status(ready))).toBeNull()
    // All of GitHub work is held: the page says that once, above the tickets.
    const all = { state: 'blocked', reason: 'tools_reduced', change } as const
    expect(heldWhy(queued, status(all))).toBeNull()
    expect(heldWhy(queued, held('cannot_confine', { repo: 'acme/other' }))).toBeNull()
    for (const other of [
      ticket(7),
      ticket(7, { stage: 'queued' }),
      ticket(7, { stage: 'replying' }),
      ticket(7, { stage: 'replying', change: { attempt: 1, state: 'published' } }),
      ticket(7, { stage: 'needs_you', stageReason: 'run_failed' }),
    ])
      expect(heldWhy(other, held('cannot_confine'))).toBeNull()
  })
})

describe('a ticket whose approved change is published', () => {
  const change = { attempt: 1, state: 'approved' } as const
  const one = (extra = {}) => ticket(7, { stage: 'replying', change, ...extra })

  it('says so, and until when it is tried, without any trouble', () => {
    expect(stageOf(one())).toBe('Publishing the change')
    expect(stageOf(one(), true)).toBe('The approved change waits')
    expect(rowNote(one(), HERE)).toBeNull()
    expect(nextStep(one(), HERE)).toContain('for up to 7 days after your approval')
  })

  it('says what to do about the last trouble, and which setting it is about', () => {
    const said = rowNote(one({ stageReason: 'not_signed_in (HTTP 401)' }), HERE)!
    expect(said.stage).toBe('Publishing the change')
    expect(said.why).toBe('The last try failed: gh is not signed in. It is tried again')
    expect(said.next).toMatch(/^Run gh auth login .* for up to 7 days after your approval/)
    expect(said.setting).toBe('work.github.gh_config_dir')
    expect(nextStep(one({ stageReason: 'publish_error' }), HERE)).toContain(
      'under turn_outbox.delivery_failed',
    )
  })

  it('waits for its repository, and is no saved answer there or in the stop', () => {
    const said = rowNote(one(), 'acme/other')!
    expect(said.stage).toBe('The approved change waits')
    expect(said.next).toContain('more than 7 days from your approval, you decide again')
    expect(said.setting).toBe('work.github.repo')
    expect(stopEffect(one())).toContain('Nothing more of the change is published')
    for (const text of [said.next, stopEffect(one())]) expect(text).not.toMatch(/answer|reply/i)
  })

  it('owes the reply like any other once it is published', () => {
    const after = one({ change: { attempt: 1, state: 'published' } })
    const answer = ticket(7, { stage: 'replying' })
    expect(stageOf(after)).toBe(stageOf(answer))
    expect(nextStep(after, HERE)).toBeNull()
    expect(rowNote(after, 'acme/other')).toEqual(rowNote(answer, 'acme/other'))
    expect(stopEffect(after)).toBe(stopEffect(answer))
  })
})

describe('what a stop does', () => {
  it('is said for every stage a ticket can be stopped in, and not made up for another', () => {
    const stages = ['queued', 'running', 'replying', 'answered', 'needs_you']
    const said = stages.map((stage) => stopEffect({ stage }))
    expect(said.every(Boolean)).toBe(true)
    expect(new Set(said).size).toBe(said.length)
    expect(stopEffect({ stage: 'stopped' })).toBeNull()
    expect(stopEffect({ stage: 'moon_phase' })).toBeNull()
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

describe('what waits for a hold of changes', () => {
  it('is not read to the end for a page that is gone', async () => {
    const rpc = new FakeRpc()
    let answer!: (value: unknown) => void
    rpc.handle('work.tickets', () => new Promise((resolve) => (answer = resolve)))
    const { wrapper } = providersFor(rpc)
    const now = status({ change: { state: 'blocked', reason: 'git_not_found' } })
    const { unmount } = renderHook(() => useHeldChanges(now), { wrapper })
    await waitFor(() => expect(rpc.callsTo('work.tickets')).toHaveLength(1))
    unmount()
    answer({ tickets: [], nextCursor: '5:5' })
    await new Promise((done) => setTimeout(done, 20))
    expect(rpc.callsTo('work.tickets')).toHaveLength(1)
  })
})
