import type { FileEntry } from '@/lib/workspace-files'
import { describe, expect, it } from 'vitest'
import {
  blockedReason,
  blockedShort,
  crumbCollapse,
  FILE_CRUMB_MIN,
  fileAge,
  FOLDER_CRUMB_MIN,
  modifiedShort,
} from './logic'
import { fill } from './text'

const file = (path: string, extra: Partial<FileEntry> = {}): FileEntry => ({
  name: path.split('/').pop() ?? path,
  path,
  type: 'file',
  kind: 'text',
  openable: true,
  ...extra,
})

describe('blockedReason', () => {
  it('explains why a row cannot be opened', () => {
    expect(blockedReason(file('a.txt'))).toBeNull()
    expect(blockedReason(file('a', { type: 'symlink', openable: false }))).toBe(
      'files.blocked.symlink',
    )
    expect(blockedReason(file('a', { openable: false, reason: 'hardlink' }))).toBe(
      'files.blocked.hardlink',
    )
    expect(blockedReason(file('a', { openable: false }))).toBe('files.blocked.other')
  })

  it('has a short word for links and hard links only', () => {
    expect(blockedShort(file('a.txt'))).toBeNull()
    expect(blockedShort(file('a', { type: 'symlink', openable: false }))).toBe(
      'files.blocked.symlink.short',
    )
    expect(blockedShort(file('a', { openable: false, reason: 'hardlink' }))).toBe(
      'files.blocked.hardlink.short',
    )
    expect(blockedShort(file('a', { openable: false }))).toBeNull()
  })
})

describe('fileAge', () => {
  const now = new Date(2026, 10, 29, 12, 0, 0).getTime()
  const ago = (ms: number) => fileAge(now - ms, now, 'now')

  it('reads like the sidebar for the last week', () => {
    expect(ago(0)).toBe('now')
    expect(ago(59_000)).toBe('now')
    expect(ago(4 * 60_000)).toBe('4m')
    expect(ago(2 * 3_600_000)).toBe('2h')
    expect(ago(3 * 86_400_000)).toBe('3d')
  })

  it('is a date past a week, with the year only when it is not this one', () => {
    expect(fileAge(new Date(2026, 10, 12, 9).getTime(), now, 'now')).toBe('12 Nov')
    expect(fileAge(new Date(2025, 10, 12, 9).getTime(), now, 'now')).toBe('12 Nov 2025')
  })

  it('never reads a future time as an age', () => {
    expect(fileAge(now + 60_000, now, 'now')).toBe('now')
  })
})

describe('fill', () => {
  it('fills known placeholders and leaves the rest', () => {
    expect(fill('{a} of {b} {c}', { a: 1, b: 'two' })).toBe('1 of two {c}')
  })
})

describe('crumbCollapse', () => {
  const base = { root: 24, chevron: 8, more: 24, file: 140 }

  it('collapses nothing while every crumb fits at its narrowest, or before layout', () => {
    expect(crumbCollapse({ ...base, available: 600, folders: [70, 90] })).toBeNull()
    // Folders may shrink to their minimum with an ellipsis: still no collapse.
    const tight = 24 + 2 * FOLDER_CRUMB_MIN + FILE_CRUMB_MIN + 3 * 8
    expect(crumbCollapse({ ...base, available: tight, folders: [200, 200] })).toBeNull()
    // Not laid out (jsdom, a hidden pane): nothing is decided.
    expect(crumbCollapse({ ...base, available: 0, folders: [200, 200] })).toBeNull()
    expect(crumbCollapse({ ...base, available: 100, folders: [] })).toBeNull()
  })

  it('collapses the middle first, keeping the top folder and the deepest that fit', () => {
    const folders = [60, 60, 60, 60, 60, 60, 60]
    // Room for root, top, "…", two deepest folders and the file.
    const room = 24 + 56 + 24 + 2 * 56 + 96 + 5 * 8
    expect(crumbCollapse({ ...base, available: room, folders })).toEqual({ from: 1, to: 5 })
  })

  it('lets the top folder go next, then every folder, never leaving a crumb at zero', () => {
    const folders = [60, 60, 60]
    // One pane: no root. Room for "…", the deepest folder and the file only.
    const room = 24 + 56 + 96 + 2 * 8
    expect(crumbCollapse({ ...base, root: 0, available: room, folders })).toEqual({
      from: 0,
      to: 2,
    })
    expect(crumbCollapse({ ...base, root: 0, available: 60, folders })).toEqual({
      from: 0,
      to: 3,
    })
  })

  it('counts a short name at its own width, not the minimum', () => {
    // "a" and "b" are narrower than the minimum: they fit where 56 would not.
    const room = 24 + 20 + 20 + 96 + 3 * 8
    expect(crumbCollapse({ ...base, available: room, folders: [20, 20] })).toBeNull()
  })
})

describe('modifiedShort', () => {
  const now = new Date(2026, 10, 29, 17, 40).getTime()

  it('says Today and the time for a file changed today', () => {
    expect(modifiedShort(new Date(2026, 10, 29, 9, 5).getTime(), now, 'Today {time}')).toBe(
      'Today 09:05',
    )
  })

  it('is a short date otherwise, with the year only when it is another one', () => {
    expect(modifiedShort(new Date(2026, 10, 28, 23, 59).getTime(), now, 'Today {time}')).toBe(
      '28 Nov',
    )
    expect(modifiedShort(new Date(2025, 0, 3).getTime(), now, 'Today {time}')).toBe('3 Jan 2025')
    expect(modifiedShort(undefined, now, 'Today {time}')).toBe('')
  })
})
