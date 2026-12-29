// Which decisions are open, and which version a dialog belongs to. The review pages of
// both apps draw what this says.
import { act, renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { WorkChange } from '@/lib/protocol/work_change.generated'
import { FakeRpc } from '@/test/fake-rpc'
import { change, FakeChanges } from '@/test/github-change'
import { move } from '@/test/github-work'
import { providersFor } from '@/test/providers'
import { useDeciding } from './use-deciding'

const file = (path: string): WorkChange['files'][number] => ({
  path,
  oldPath: null,
  status: 'modified',
  added: 1,
  removed: 1,
  flags: [],
})

function open(first: WorkChange | null, work = new FakeChanges(new FakeRpc())) {
  const { wrapper } = providersFor(work.rpc)
  const view = renderHook(
    ({ on, newer }: { on: WorkChange | null; newer: WorkChange | null }) =>
      useDeciding('t7', on, newer),
    { wrapper, initialProps: { on: first, newer: null as WorkChange | null } },
  )
  return {
    now: () => view.result.current,
    show: (on: WorkChange | null, newer: WorkChange | null = null) => view.rerender({ on, newer }),
  }
}

describe('a dialog', () => {
  it('is about the version it was opened for, as it was then', () => {
    const one = change()
    const page = open(one)
    expect(page.now().deciding).toBeNull()
    act(() => page.now().openDialog('approve'))
    expect(page.now().deciding).toEqual({ what: 'approve', about: one, unseen: 1, over: false })
    act(() => page.now().closeDialog())
    expect(page.now().deciding).toBeNull()
  })

  it.each<[string, Partial<WorkChange>]>([
    ['another run', { attempt: 2 }],
    ['another commit', { commit: 'e'.repeat(40) }],
    ['another digest', { approvalDigest: 'e'.repeat(64) }],
    ['no digest any more', { approvalDigest: null }],
    ['an approval', { state: 'approved', approvalDigest: null, approvedAt: 5 }],
    ['an approval that came to nothing', { approvedAt: 5 }],
    ['a push', { pushedAt: 5 }],
  ])('is over with %s, and stays about what it was opened for', (_name, extra) => {
    const one = change()
    const page = open(one)
    act(() => page.now().openDialog('approve'))
    page.show(change(extra))
    expect(page.now().deciding).toMatchObject({ over: true })
    expect(page.now().deciding!.about).toBe(one)
    // For good: what it was opened for may be up for a decision again, for another dialog.
    page.show(one)
    expect(page.now().deciding).toMatchObject({ over: true })
  })

  it.each(['approve', 'revise', 'discard'] as const)(
    'to %s is over once another version is there, though its own stays on the page',
    (what) => {
      const one = change()
      const page = open(one)
      act(() => page.now().openDialog(what))
      page.show(one, change({ attempt: 2 }))
      expect(page.now().ready).toBe(false)
      expect(page.now().deciding).toMatchObject({ what, over: true })
    },
  )

  it('is over when the change is gone, and is not opened where there is none', () => {
    const page = open(change())
    act(() => page.now().openDialog('discard'))
    page.show(null)
    expect(page.now().deciding).toMatchObject({ over: true })
    const none = open(null)
    act(() => none.now().openDialog('approve'))
    expect(none.now().deciding).toBeNull()
  })

  it('counts the files whose lines were not in view, of this version alone', () => {
    const files = [file('a.py'), file('b.py'), file('c.py')]
    const page = open(change({ files }))
    act(() => page.now().onSeen('a.py'))
    act(() => page.now().onSeen('a.py'))
    act(() => page.now().openDialog('approve'))
    expect(page.now().deciding!.unseen).toBe(2)
    // The next version may have other lines in the same file.
    page.show(change({ files, attempt: 2, commit: 'e'.repeat(40) }))
    act(() => page.now().openDialog('approve'))
    expect(page.now().deciding!.unseen).toBe(3)
  })
})

describe('what is open for a decision', () => {
  it.each(['writing', 'approved', 'published', 'discarded'] as const)(
    'is nothing on a version that is %s, and nobody asks whether its ticket waits',
    async (state) => {
      const work = new FakeChanges(new FakeRpc(), change({ state, approvalDigest: null }))
      const page = open(work.versions[0]!, work)
      await act(async () => {})
      expect(page.now()).toMatchObject({ ready: false, waits: false })
      expect(work.reads('work.tickets')).toBe(0)
    },
  )

  it.each(['failed', 'superseded'] as const)(
    'is another version of one that is %s, once its ticket waits',
    async (state) => {
      const work = new FakeChanges(new FakeRpc(), change({ state, approvalDigest: null }))
      const page = open(work.versions[0]!, work)
      expect(page.now()).toMatchObject({ ready: false, waits: false })
      await waitFor(() => expect(page.now().waits).toBe(true))
      act(() => page.now().openDialog('revise'))
      expect(page.now().deciding).toMatchObject({ over: false })
      // There is nothing to approve or to discard.
      act(() => page.now().openDialog('approve'))
      expect(page.now().deciding).toMatchObject({ over: true })
      // Another version is there: that one is asked about, not this one.
      page.show(work.versions[0]!, change({ attempt: 2 }))
      expect(page.now().waits).toBe(false)
    },
  )

  it('is nothing while the ticket of a failed version goes on', async () => {
    const work = new FakeChanges(new FakeRpc(), change({ state: 'failed', approvalDigest: null }))
    move(work.asked, 'queued')
    const page = open(work.versions[0]!, work)
    await waitFor(() => expect(work.reads('work.tickets')).toBe(2))
    expect(page.now().waits).toBe(false)
  })
})
