import { beforeEach, describe, expect, it } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { buildAttentionItems } from './attention-inbox'
import { readableActivity, useActivityInbox, type ActivityItem } from './activity-inbox'
import {
  bindActivityInbox,
  loadActivityInbox,
  markActivityRead,
  parseActivityItem,
} from './activity-sync'

const wire = (
  id: string,
  kind: string,
  createdAt: number,
  extra: Record<string, unknown> = {},
) => ({
  id,
  kind,
  state: kind === 'approval' ? 'needs_you' : 'done',
  needsInput: kind === 'approval' || kind === 'question',
  read: false,
  createdAt,
  sessionKey: 'agent:main:subagent:c',
  title: id,
  preview: '',
  ...extra,
})

beforeEach(() => useActivityInbox.getState().reset())

describe('activity inbox store', () => {
  it('drops items it does not know', () => {
    expect(parseActivityItem({ id: 'x', kind: 'mystery', state: 'done' })).toBeNull()
    expect(parseActivityItem(wire('child:a', 'child', 5))).toMatchObject({ kind: 'child' })
  })

  it('reads again on activity.changed, and lists nothing from a gateway without it', async () => {
    const rpc = new FakeRpc()
    const off = bindActivityInbox(rpc)
    rpc.emit('_hello', {})
    await loadActivityInbox(rpc)
    expect(useActivityInbox.getState()).toMatchObject({ items: [], loaded: true })

    rpc.handle('activity.inbox', { items: [wire('child:a', 'child', 5)] })
    rpc.emit('activity.changed', { reasons: ['child'] })
    await loadActivityInbox(rpc)
    expect(useActivityInbox.getState().items.map((i) => i.id)).toEqual(['child:a'])
    off()
  })

  it('hides what is marked read at once, and brings it back when refused', async () => {
    const rpc = new FakeRpc().handle('activity.inbox', {
      items: [wire('child:a', 'child', 5), wire('approval:exec:1', 'approval', 6)],
    })
    await loadActivityInbox(rpc)
    rpc.handle('activity.mark_read', () => {
      throw new Error('nope')
    })
    await expect(markActivityRead(rpc, ['child:a', 'approval:exec:1'])).rejects.toThrow('nope')
    expect(rpc.callsTo('activity.mark_read')).toEqual([{ ids: ['child:a'] }])
    expect(readableActivity(useActivityInbox.getState()).map((i) => i.id)).toEqual(['child:a'])

    rpc.handle('activity.mark_read', { marked: 1 })
    rpc.handle('activity.inbox', { items: [wire('approval:exec:1', 'approval', 6)] })
    await markActivityRead(rpc, 'all')
    expect(rpc.callsTo('activity.mark_read')[1]).toEqual({ all: true })
    expect(readableActivity(useActivityInbox.getState())).toEqual([])
  })

  it('marks all read on the gateway up to the time of the list it showed', async () => {
    const rpc = new FakeRpc()
      .handle('activity.inbox', { items: [wire('child:a', 'child', 5)], now: 1_000 })
      .handle('activity.mark_read', { marked: 7 })
    await loadActivityInbox(rpc)
    await markActivityRead(rpc, 'all')
    // Every unread item up to then, past the page listed: not the ids on screen.
    expect(rpc.callsTo('activity.mark_read')).toEqual([{ all: true, before: 1_000 }])
  })

  it('joins the attention inbox after the questions, newest first', () => {
    const items = [
      wire('child:old', 'child', 1),
      wire('cron:r', 'cron', 3, { state: 'failed' }),
      wire('child:new', 'child', 2),
    ].map((w) => parseActivityItem(w) as ActivityItem)
    const built = buildAttentionItems({
      approvals: [],
      questions: [
        {
          id: 'question:s',
          sessionKey: 's',
          questions: [{ question: 'Q?', options: [], multiSelect: false }],
          toolUseId: null,
          presentedAt: 0,
        },
      ],
      issues: [],
      activity: items,
    })
    expect(built.map((i) => i.kind)).toEqual(['question', 'child', 'child', 'cron'])
    expect(built.slice(1).map((i) => i.id)).toEqual(['child:new', 'child:old', 'cron:r'])
    expect(built.find((i) => i.id === 'cron:r')!.severity).toBe('error')
  })
})
