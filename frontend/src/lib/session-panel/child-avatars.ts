import type { InfiniteData } from '@tanstack/react-query'
import { childFromWire, type ChildrenPageWire, type SubagentChild } from './children'
import { avatarsFor, type AvatarSpec } from '../subagent-avatar'

/** The children query's cache key (`sessions.children`, paged) for one parent. */
export const childrenQueryKey = (key: string) => ['session-panel', 'children', key] as const

/** The avatars of one session's children, by key: spawn order tells neighbours apart. */
export function childAvatars(
  children: readonly Pick<SubagentChild, 'key' | 'createdAt'>[],
): Map<string, AvatarSpec> {
  return avatarsFor(children.map((child) => ({ seed: child.key, order: child.createdAt })))
}

/** The same, from the pages the Session tab has cached. */
export function cachedChildAvatars(
  data: InfiniteData<ChildrenPageWire> | undefined,
): Map<string, AvatarSpec> | null {
  if (!data) return null
  return childAvatars(
    data.pages
      .flatMap((page) => page?.children ?? [])
      .filter((row) => typeof row?.key === 'string')
      .map(childFromWire),
  )
}
