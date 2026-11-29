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
