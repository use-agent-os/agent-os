import type { FailureKind, FileEntry } from '@/lib/workspace-files'
import { shortAge } from '~/lib/relative-time'
import type { MessageKey } from '~/i18n'

/**
 * The desktop's wording for the shared file browser logic
 * (`@/lib/workspace-files`): the title and body of each failure kind, why a
 * listed entry cannot be opened, and how old a file reads in the tree.
 * Everything that is not wording lives in the shared modules.
 */

export const FAILURE_TITLE: Record<FailureKind, MessageKey> = {
  outdated: 'files.error.outdated.title',
  denied: 'files.error.denied.title',
  unsafe: 'files.error.unsafe.title',
  not_found: 'files.error.notFound.title',
  too_large: 'files.error.tooLarge.title',
  unsupported: 'files.error.unsupported.title',
  failed: 'files.error.failed.title',
}

export const FAILURE_BODY: Record<FailureKind, MessageKey> = {
  outdated: 'files.error.outdated.body',
  denied: 'files.error.denied.body',
  unsafe: 'files.error.unsafe.body',
  not_found: 'files.error.notFound.body',
  too_large: 'files.error.tooLarge.body',
  unsupported: 'files.error.unsupported.body',
  failed: 'files.error.failed.body',
}

/** Why a listed entry cannot be opened: the full sentence, for its tooltip and description. */
export function blockedReason(entry: FileEntry): MessageKey | null {
  if (entry.openable) return null
  if (entry.type === 'symlink' || entry.reason === 'symlink') return 'files.blocked.symlink'
  if (entry.reason === 'hardlink') return 'files.blocked.hardlink'
  return 'files.blocked.other'
}

/** The short word at the right of a blocked row (`link`, `hard link`), or null. */
export function blockedShort(entry: FileEntry): MessageKey | null {
  if (entry.openable) return null
  if (entry.type === 'symlink' || entry.reason === 'symlink') return 'files.blocked.symlink.short'
  if (entry.reason === 'hardlink') return 'files.blocked.hardlink.short'
  return null
}

const MINUTE = 60_000
const WEEK = 7 * 24 * 60 * MINUTE

/** A file changed this recently reads `now` in the signal colour. */
export const FRESH_MS = MINUTE

/**
 * How long ago a file changed, in the sidebar's short form: `now`, `4m`,
 * `2h`, `3d`, then a date such as `12 Nov` (with the year when it is not
 * this one). `nowWord` is the catalog's word for under a minute.
 */
export function fileAge(mtimeMs: number, now: number, nowWord: string): string {
  const delta = Math.max(0, now - mtimeMs)
  if (delta < MINUTE) return nowWord
  if (delta < WEEK) return shortAge(mtimeMs, now)
  const date = new Date(mtimeMs)
  const sameYear = date.getFullYear() === new Date(now).getFullYear()
  return date.toLocaleDateString(
    'en-GB',
    sameYear
      ? { day: 'numeric', month: 'short' }
      : { day: 'numeric', month: 'short', year: 'numeric' },
  )
}

/**
 * When a file changed, in the preview's meta line: `Today 14:31` (the
 * caller's `todayTemplate`, with `{time}`) for today, else a short date such
 * as `12 Nov`, with the year when it is not this one. Short on purpose: it
 * shares one line with the size and must not be what gets cut at 340 px.
 */
export function modifiedShort(mtimeMs: number | undefined, now: number, todayTemplate: string) {
  if (!mtimeMs) return ''
  const date = new Date(mtimeMs)
  const today = new Date(now)
  const two = (n: number) => String(n).padStart(2, '0')
  if (date.toDateString() === today.toDateString()) {
    return todayTemplate.replace('{time}', `${two(date.getHours())}:${two(date.getMinutes())}`)
  }
  return date.toLocaleDateString(
    'en-GB',
    date.getFullYear() === today.getFullYear()
      ? { day: 'numeric', month: 'short' }
      : { day: 'numeric', month: 'short', year: 'numeric' },
  )
}

/** The narrowest a folder crumb gets before folders collapse: a few letters and an ellipsis. */
export const FOLDER_CRUMB_MIN = 56
/** The narrowest the file's own crumb gets: its name is the last thing to give way. */
export const FILE_CRUMB_MIN = 96

/**
 * The narrowest a crumb gets: `min`, or its own natural width when that is
 * less (a short name is never padded out). Null before it is measured: the
 * stylesheet's default floor holds.
 */
export function crumbFloor(natural: number | undefined, min: number): number | null {
  return natural && natural > 0 ? Math.min(natural, min) : null
}

/** What the breadcrumbs need to fit, in CSS px, as measured. */
export interface CrumbMeasure {
  /** The trail's own width. 0 (not laid out): nothing is collapsed. */
  available: number
  /** The root crumb, 0 where it is hidden (one pane). */
  root: number
  /** Each folder crumb at its natural width, top first. */
  folders: readonly number[]
  /** The file's crumb at its natural width. */
  file: number
  /** One separator between two crumbs. */
  chevron: number
  /** The "…" crumb that stands for collapsed folders. */
  more: number
}

/** Folders `from` (inclusive) to `to` (exclusive) collapsed into one "…" crumb. */
export interface CrumbCollapse {
  from: number
  to: number
}

/**
 * Which folders of a breadcrumb trail collapse into one "…" crumb. Folders
 * shrink first, each to FOLDER_CRUMB_MIN with its own ellipsis, and the file
 * to FILE_CRUMB_MIN; when even that does not fit, the middle folders go,
 * then the top one, then the rest. The deepest folder stays longest (it is
 * where the file is), then the top one (where the trail starts). Null:
 * nothing collapses.
 */
export function crumbCollapse(m: CrumbMeasure): CrumbCollapse | null {
  const n = m.folders.length
  if (m.available <= 0 || n === 0) return null
  const least = (w: number, min: number) => crumbFloor(w, min) ?? 0
  const need = (hidden: CrumbCollapse | null) => {
    let width = m.root + least(m.file, FILE_CRUMB_MIN)
    let items = (m.root > 0 ? 1 : 0) + 1
    m.folders.forEach((w, i) => {
      if (hidden && i >= hidden.from && i < hidden.to) return
      width += least(w, FOLDER_CRUMB_MIN)
      items += 1
    })
    if (hidden) {
      width += m.more
      items += 1
    }
    return width + m.chevron * (items - 1)
  }
  if (need(null) <= m.available) return null
  const tries: CrumbCollapse[] = []
  // Keep the top folder and as many of the deepest as fit (one at least)…
  for (let tail = n - 2; tail >= 1; tail -= 1) tries.push({ from: 1, to: n - tail })
  // …then the deepest without the top: the file's own folder says more…
  for (let tail = n - 1; tail >= 1; tail -= 1) tries.push({ from: 0, to: n - tail })
  // …then the top alone, then none.
  if (n > 1) tries.push({ from: 1, to: n })
  tries.push({ from: 0, to: n })
  return tries.find((hidden) => need(hidden) <= m.available) ?? { from: 0, to: n }
}
