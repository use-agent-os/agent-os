// The part that loads at startup, where the rest of it does not load.
import { act } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { refreshAttention, useAttentionReads } from '@/lib/attention-reads'
import { FakeRpc } from '@/test/fake-rpc'
import { bindGitHubNeeds } from './github-needs'

const watch = vi.hoisted(() => ({ missing: true, started: vi.fn(() => () => {}) }))
vi.mock('~/lib/github-needs-watch', () => ({
  get watchGitHubNeeds() {
    return watch.started
  },
}))
vi.mock('~/components/AttentionTicket', () => ({
  get AttentionTicket() {
    if (watch.missing) throw new Error('Failed to fetch dynamically imported module')
    return () => null
  },
}))

afterEach(() => useAttentionReads.setState({}, true))
const settled = () => act(() => new Promise<void>((done) => setTimeout(done, 20)))

it('counts as a failed read, and Try again loads it', async () => {
  const rpc = new FakeRpc()
  rpc.methods = ['work.status']
  const off = bindGitHubNeeds(rpc.asClient())
  rpc.emit('_hello', {})
  await vi.waitFor(() => expect(useAttentionReads.getState().github?.failed).toBe(true))
  expect(watch.started).not.toHaveBeenCalled()
  watch.missing = false
  refreshAttention()
  await vi.waitFor(() => expect(watch.started).toHaveBeenCalledOnce())
  off()
})

it('loads nothing for a gateway without GitHub work, and reports nothing', async () => {
  watch.started.mockClear()
  const rpc = new FakeRpc()
  rpc.methods = ['sessions.list']
  const off = bindGitHubNeeds(rpc.asClient())
  rpc.emit('_hello', {})
  await settled()
  expect(watch.started).not.toHaveBeenCalled()
  expect(useAttentionReads.getState().github).toBeUndefined()
  // The next gateway has it.
  rpc.methods = ['work.status']
  rpc.emit('_hello', {})
  await vi.waitFor(() => expect(watch.started).toHaveBeenCalledOnce())
  off()
  rpc.emit('_hello', {})
  await settled()
  expect(watch.started).toHaveBeenCalledOnce()
})
