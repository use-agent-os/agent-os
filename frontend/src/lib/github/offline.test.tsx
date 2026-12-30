// The browser has no network, and the gateway answers all the same: it runs on this machine.
import { onlineManager } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { change, FakeChanges } from '@/test/github-change'
import { event, status, ticket } from '@/test/github-work'
import { providersFor } from '@/test/providers'
import { usePatch, useReview, useTicketWaits } from './use-review'
import { useAllTickets } from './use-tickets'
import { useEvents, useWorkStatus } from './use-work'

const version = change()
beforeEach(() => onlineManager.setOnline(false))
afterEach(() => onlineManager.setOnline(true))

it.each<[string, () => unknown, unknown]>([
  ['the state', () => useWorkStatus().data?.repo, 'acme/site'],
  ['the tickets', () => useAllTickets('all', true).answered.data?.rows[0]?.ticketId, 't8'],
  ['the decisions', () => useEvents(null, 12).data?.rows[0]?.eventId, 'e1'],
  ['the change', () => useReview('t7').shown?.commit, version.commit],
  ['its lines', () => typeof usePatch(version, version.files![0]!, true).data, 'string'],
  ['whether its ticket waits', () => useTicketWaits('t8', true), true],
])('%s', async (_name, read, expected) => {
  const rpc = new FakeRpc()
  const work = new FakeChanges(rpc, version)
  work.tickets.push(ticket(8))
  work.events = [event(1)]
  const { result } = renderHook(read, { wrapper: providersFor(rpc).wrapper })
  await waitFor(() => expect(result.current).toBe(expected))
})

it('a second try after a read that failed', async () => {
  const rpc = new FakeRpc()
  let asked = 0
  rpc.handle('work.status', () => {
    if (++asked === 1) throw new Error('Connection closed')
    return status()
  })
  const { result } = renderHook(() => useWorkStatus(), { wrapper: providersFor(rpc).wrapper })
  await waitFor(() => expect(result.current.data?.repo).toBe('acme/site'), { timeout: 4_000 })
  expect(asked).toBe(2)
})

it('sends nothing for a page that was left before there was a connection', async () => {
  const rpc = new FakeRpc()
  rpc.handle('work.status', () => status())
  let connect!: () => void
  const up = new Promise<void>((done) => (connect = done))
  rpc.waitForConnection = () => up
  const { wrapper } = providersFor(rpc)
  for (let i = 0; i < 5; i++) renderHook(() => useWorkStatus(), { wrapper }).unmount()
  const last = renderHook(() => useWorkStatus(), { wrapper })
  await act(async () => connect())
  await waitFor(() => expect(last.result.current.data).toBeTruthy())
  expect(rpc.callsTo('work.status')).toHaveLength(1)
})
