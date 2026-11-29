import type { FileEntry } from '@/lib/workspace-files'
import { describe, expect, it } from 'vitest'
import {
  blockedReason,
  blockedShort,
  crumbCollapse,
  crumbFloor,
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

  // The trail at a 340 px panel in one pane: about 298 px, no root glyph.
  const narrow = { root: 0, chevron: 8, more: 24, available: 298 }

  it('leaves one long folder to shrink with its own ellipsis: it fits at its floor', () => {
    // research / <a 577 px folder name> / reviewer-notes.md
    const m = { ...narrow, folders: [66, 577], file: 128 }
    expect(crumbCollapse(m)).toBeNull()
    // At their floors the crumbs fit with room to spare, so the file's name
    // is whole and the long folder takes what is left (CSS shrinks it).
    const floors = 56 + 56 + 128 + 2 * 8
    expect(floors).toBeLessThanOrEqual(m.available)
  })

  it('leaves a long file name to shrink with its own ellipsis under a folder', () => {
    expect(crumbCollapse({ ...narrow, folders: [66], file: 640 })).toBeNull()
    expect(crumbCollapse({ ...narrow, folders: [577], file: 640 })).toBeNull()
    // Straight under the root: nothing to collapse, the file shrinks alone.
    expect(crumbCollapse({ ...narrow, folders: [], file: 900 })).toBeNull()
  })

  it('collapses the middle of a deep path, long names and all, and keeps the file last', () => {
    const folders = [66, 577, 40, 300, 90, 120, 70]
    // "…" + the top and the deepest folders at their floors + the file's.
    const hidden = crumbCollapse({ ...narrow, folders, file: 640 })
    expect(hidden).toEqual({ from: 1, to: 6 })
    // What stays fits: top 56, "…" 24, deepest 56, file 96, three chevrons.
    expect(56 + 24 + 56 + 96 + 3 * 8).toBeLessThanOrEqual(narrow.available)
    // A wider trail keeps more of the deepest folders.
    expect(crumbCollapse({ ...narrow, available: 420, folders, file: 640 })).toEqual({
      from: 1,
      to: 4,
    })
  })

  it('at every width, what it keeps fits at the floors, and it keeps the most that do', () => {
    const paths = [
      { folders: [577], file: 128 },
      { folders: [66, 577], file: 640 },
      { folders: [577, 577, 577], file: 640 },
      { folders: [30, 40, 50, 60, 70, 80, 90, 100], file: 128 },
      { folders: [577, 20, 577, 20, 577], file: 30 },
    ]
    const floorsOf = (
      folders: number[],
      file: number,
      hidden: { from: number; to: number } | null,
    ) => {
      const kept = folders.filter((_, i) => !hidden || i < hidden.from || i >= hidden.to)
      const widths = [
        ...kept.map((w) => Math.min(w, FOLDER_CRUMB_MIN)),
        ...(hidden ? [24] : []),
        Math.min(file, FILE_CRUMB_MIN),
      ]
      return widths.reduce((a, b) => a + b, 0) + 8 * (widths.length - 1)
    }
    for (const { folders, file } of paths) {
      for (let available = 200; available <= 760; available += 20) {
        const hidden = crumbCollapse({ ...narrow, available, folders, file })
        expect(
          floorsOf(folders, file, hidden),
          `${folders.join()} at ${available}`,
        ).toBeLessThanOrEqual(available)
        // Never more than needed: with nothing collapsed it would not fit.
        if (hidden) expect(floorsOf(folders, file, null)).toBeGreaterThan(available)
        // Every crumb that stays is visible: never a zero-width floor.
        if (hidden) expect(hidden.to - hidden.from).toBeGreaterThan(0)
      }
    }
  })
})

describe('crumbFloor', () => {
  it('is the minimum, or a short name’s own width, and nothing before it is measured', () => {
    expect(crumbFloor(577, FOLDER_CRUMB_MIN)).toBe(56)
    expect(crumbFloor(640, FILE_CRUMB_MIN)).toBe(96)
    expect(crumbFloor(20, FOLDER_CRUMB_MIN)).toBe(20)
    expect(crumbFloor(0, FOLDER_CRUMB_MIN)).toBeNull()
    expect(crumbFloor(undefined, FILE_CRUMB_MIN)).toBeNull()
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
