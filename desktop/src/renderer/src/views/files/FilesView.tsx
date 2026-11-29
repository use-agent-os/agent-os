import type { FilesReveal } from '@/lib/workspace-files-view'

export interface FilesViewProps {
  /** The session the panel is bound to; null where no conversation is open. */
  sessionKey: string | null
  /** Whose workspace is shown. */
  agentId: string
  /** The Files tab is the selected tab of an open panel. */
  active: boolean
  /** A one-shot request to show a path, from a tool row. */
  reveal: FilesReveal | null
}

/** The workspace panel's Files tab. */
export function FilesView(props: FilesViewProps) {
  void props
  return null
}
