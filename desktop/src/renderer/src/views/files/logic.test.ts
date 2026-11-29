import type { FileEntry } from '@/lib/workspace-files'
import { describe, expect, it } from 'vitest'
import { blockedReason, blockedShort, fileAge } from './logic'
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
