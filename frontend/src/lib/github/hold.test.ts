// Which holds of changes are the owner's to end, and what waits for one.
import { beforeEach, describe, expect, it } from 'vitest'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import type { HeldChanges } from '@/lib/waiting-tickets'
import { FakeRpc } from '@/test/fake-rpc'
import { FakeWork, status, ticket } from '@/test/github-work'
import { ownerHold, readHeld } from './hold'
import { CHANGE_HOLD_WORDS, HOLD_WORDS } from './words'

const holds = (reason: string | null, extra = {}) =>
  status({ change: { state: 'blocked', reason }, ...extra })

/** Every reason the gateway has, and whether it calls the owner. */
const CALLS_THE_OWNER: Record<string, boolean> = {
  disabled: false,
  not_available: false,
  repository_changed: false,
  change_nobody_allowed: true,
  change_user_cannot_ask: true,
  check_command_missing: true,
  check_path_refused: true,
  change_tools_reduced: true,
  git_not_found: true,
  cannot_confine: true,
}

describe('a hold of changes', () => {
  it('has a choice here for each reason there is', () => {
    expect(Object.keys(CALLS_THE_OWNER).sort()).toEqual(Object.keys(CHANGE_HOLD_WORDS).sort())
  })

  it.each(Object.entries(CALLS_THE_OWNER))('%s calls the owner: %s', (reason, calls) => {
    expect(ownerHold(holds(reason))).toBe(calls ? reason : null)
  })

  it('that is switched off calls nobody, as the gateway says it', () => {
    expect(ownerHold(status({ change: { state: 'off', reason: 'disabled' } }))).toBeNull()
    expect(ownerHold(status({ change: { state: 'ready', reason: null } }))).toBeNull()
    expect(ownerHold(undefined)).toBeNull()
  })

  it('calls the owner for a reason this version does not know', () => {
    expect(ownerHold(holds('moon_phase'))).toBe('moon_phase')
    expect(ownerHold(holds(null))).toBeNull()
  })

  it.each(Object.keys(HOLD_WORDS))('is not told beside a hold of all GitHub work: %s', (reason) => {
    const state = reason === 'safe_mode' ? 'held' : 'blocked'
    expect(ownerHold(holds(reason, { state, reason }))).toBeNull()
    // The setup of changes is looked at first, so that can be what it names.
    expect(ownerHold(holds('check_command_missing', { state, reason }))).toBeNull()
  })

  it('is told also while reading GitHub fails: it is another trouble', () => {
    const failing = holds('git_not_found', { state: 'failing', lastError: 'unreachable' })
    expect(ownerHold(failing)).toBe('git_not_found')
  })
})

describe('what waits for it', () => {
  let work: FakeWork
  const read = (reason = 'check_command_missing', extra = {}) =>
    readHeld(work.rpc, holds(reason, extra))
  const ids = (held: HeldChanges | null) => held?.tickets.map((it) => it.ticketId)
  const queued = (number: number, extra: Partial<WorkTicket> = {}) =>
    ticket(number, { stage: 'queued', stageReason: 'change_held', ...extra })
  const approved = (number: number, extra: Partial<WorkTicket> = {}) =>
    ticket(number, { stage: 'replying', change: { attempt: 1, state: 'approved' }, ...extra })
  beforeEach(() => {
    work = new FakeWork(new FakeRpc())
  })

  it('is each ticket whose change is to be written or published', async () => {
    work.tickets = [
      queued(1),
      approved(2),
      ticket(3, { stage: 'queued' }),
      ticket(4, { stage: 'replying' }),
      approved(5, { change: { attempt: 1, state: 'published' } }),
      ticket(6, { stage: 'needs_you', stageReason: 'run_failed' }),
    ]
    expect(await read()).toEqual({
      reason: 'check_command_missing',
      tickets: [
        { ticketId: 't1', attempt: 1 },
        { ticketId: 't2', attempt: 1 },
      ],
    })
  })

  it('is nothing without one, or with those of another repository', async () => {
    work.tickets = [ticket(3, { stage: 'queued' })]
    expect(await read()).toBeNull()
    work.tickets = [queued(1, { repo: 'acme/old' }), approved(2, { repo: 'acme/old' })]
    expect(await read()).toBeNull()
    // GitHub's names ignore letter case.
    expect(ids(await read('git_not_found', { repo: 'ACME/Old' }))).toEqual(['t1', 't2'])
  })

  it('is found behind more questions than one answer lists', async () => {
    const questions = Array.from({ length: 150 }, (_, i) => ticket(i + 2, { stage: 'queued' }))
    work.tickets = [queued(1), ...questions]
    expect(ids(await read())).toEqual(['t1'])
  })

  it('is found once when it moves on between two answers', async () => {
    const one = queued(1)
    work.tickets = [one]
    const list = work.rpc.handlers.get('work.tickets')!
    work.rpc.handle('work.tickets', async (params: Record<string, unknown>) => {
      const answer = await list(params)
      Object.assign(one, approved(1))
      return answer
    })
    expect(ids(await read())).toEqual(['t1'])
    expect(work.reads('work.tickets')).toBe(2)
  })

  it('is not asked for without an end when the gateway names the same place again', async () => {
    work.rpc.handle('work.tickets', () => {
      // Else a loop would hold the test itself.
      if (work.reads('work.tickets') > 20) throw new Error('without an end')
      return { tickets: [queued(1)], nextCursor: '5:5' }
    })
    expect(ids(await read())).toEqual(['t1'])
    // Twice for each stage: the second answer leads nowhere.
    expect(work.reads('work.tickets')).toBe(4)
  })

  it('is not asked for any more once nobody wants to know', async () => {
    const page = new AbortController()
    work.rpc.handle('work.tickets', () => {
      page.abort()
      return { tickets: [queued(1)], nextCursor: '5:5' }
    })
    const reading = readHeld(work.rpc, holds('git_not_found'), page.signal)
    await expect(reading).rejects.toThrow(/abort/i)
    expect(work.reads('work.tickets')).toBe(1)
  })

  it('is not asked for while no hold calls the owner', async () => {
    work.tickets = [queued(1)]
    expect(await read('disabled')).toBeNull()
    expect(work.reads('work.tickets')).toBe(0)
  })
})
