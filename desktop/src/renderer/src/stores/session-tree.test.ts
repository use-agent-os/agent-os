import { beforeEach, describe, expect, it } from 'vitest'
import { reloadSessionTree, useSessionTree } from './session-tree'

const KEY = 'agentos-desktop.openSessions'
const open = () => [...useSessionTree.getState().open]

beforeEach(() => {
  localStorage.clear()
  reloadSessionTree()
})

describe('which sessions are disclosed', () => {
  it('starts with every session closed', () => {
    expect(open()).toEqual([])
  })

  it('remembers an opened session across a relaunch, and a closed one as closed', () => {
    useSessionTree.getState().setOpen('p1', true)
    useSessionTree.getState().setOpen('p2', true)
    reloadSessionTree()
    expect(open()).toEqual(['p1', 'p2'])
    useSessionTree.getState().setOpen('p1', false)
    reloadSessionTree()
    expect(open()).toEqual(['p2'])
  })

  it('opens the parents of the session on screen, and stores them', () => {
    useSessionTree.getState().setOpen('a', true)
    useSessionTree.getState().openAll(['a', 'b', 'c'])
    expect(open()).toEqual(['a', 'b', 'c'])
    expect(JSON.parse(localStorage.getItem(KEY) ?? '[]')).toEqual(['a', 'b', 'c'])
  })

  it('does not write when nothing changes', () => {
    useSessionTree.getState().setOpen('a', true)
    const before = useSessionTree.getState().open
    useSessionTree.getState().setOpen('a', true)
    useSessionTree.getState().openAll(['a'])
    expect(useSessionTree.getState().open).toBe(before)
  })

  it('keeps a row closed during a search out of what is stored', () => {
    useSessionTree.getState().setOpen('a', true)
    useSessionTree.getState().setShut('a', true)
    expect([...useSessionTree.getState().shut]).toEqual(['a'])
    reloadSessionTree()
    expect(open()).toEqual(['a'])
    expect(useSessionTree.getState().shut.size).toBe(0)
    useSessionTree.getState().setShut('a', true)
    useSessionTree.getState().clearShut()
    expect(useSessionTree.getState().shut.size).toBe(0)
  })

  it('opening the parents of the session on screen reopens one closed during a search', () => {
    useSessionTree.getState().setShut('a', true)
    useSessionTree.getState().setShut('z', true)
    useSessionTree.getState().openAll(['a', 'b'])
    expect([...useSessionTree.getState().shut]).toEqual(['z'])
    expect(open()).toEqual(['a', 'b'])
  })

  it('reads a corrupt or foreign value as nothing open', () => {
    localStorage.setItem(KEY, '{not json')
    reloadSessionTree()
    expect(open()).toEqual([])
    localStorage.setItem(KEY, JSON.stringify(['ok', 7, null, { a: 1 }]))
    reloadSessionTree()
    expect(open()).toEqual(['ok'])
  })

  it('stores the newest 500, so a long-lived install does not grow without end', () => {
    useSessionTree.getState().openAll(Array.from({ length: 520 }, (_, i) => `k${i}`))
    const stored = JSON.parse(localStorage.getItem(KEY) ?? '[]') as string[]
    expect(stored).toHaveLength(500)
    expect(stored[0]).toBe('k20')
    expect(stored.at(-1)).toBe('k519')
  })
})
