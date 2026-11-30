// The wire shapes of `checkpoints.summary` and `checkpoints.diff`
// (gateway/rpc_checkpoints.py) and the small derivations the Session tab
// makes from them. Pure.

import { plain } from './text'

export type ChangeStatus = 'added' | 'modified' | 'deleted' | 'renamed'

/** Why a summary has nothing to show. */
export type ChangesReason = 'no_checkpoints' | 'disabled' | 'git_missing' | 'error'

export interface ChangedFileWire {
  path: string
  old_path?: string | null
  status?: string | null
  /** Null for a binary file. */
  added?: number | null
  removed?: number | null
  binary?: boolean
  root?: string | null
  /** Short workspace name; a UI shows it, never the absolute `root`. */
  root_label?: string | null
  /** The path to show: prefixed with `root_label` when the session has several workspaces. */
  display_path?: string | null
  lossy_path?: boolean
}

export interface ChangesSummaryWire {
  key?: string
  available?: boolean
  reason?: string | null
  added?: number
  removed?: number
  files_changed?: number
  binary_files?: number
  files?: ChangedFileWire[]
  files_truncated?: boolean
  computed_at?: number | null
  /** Some workspaces answered and others failed. */
  partial?: boolean
}

export interface FileDiffWire {
  available?: boolean
  reason?: string | null
  path?: string | null
  old_path?: string | null
  status?: string | null
  binary?: boolean
  text?: string
  truncated?: boolean
  /** Size of the whole diff when `truncated`; null when the gateway could not count it. */
  total_bytes?: number | null
}

export function changeStatus(raw: unknown): ChangeStatus {
  return raw === 'added' || raw === 'deleted' || raw === 'renamed' ? raw : 'modified'
}

export function changesReason(raw: unknown): ChangesReason {
  return raw === 'disabled' || raw === 'git_missing' || raw === 'error' ? raw : 'no_checkpoints'
}

/** A count from the wire as a non-negative integer. */
export function count(value: unknown): number {
  const n = Number(value)
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0
}

/** A file's identity in the list: a path can change under several roots. */
export function fileId(file: ChangedFileWire): string {
  return `${file.root ?? ''}\u0000${file.path}`
}

/** The file to show first: the first one with a text diff, else the first. */
export function firstFile(files: readonly ChangedFileWire[]): ChangedFileWire | undefined {
  return files.find((file) => !file.binary) ?? files[0]
}

/** The path to show for a file: the gateway's `display_path`, never the absolute root. */
export function shownPath(file: ChangedFileWire): string {
  return plain(file.display_path || file.path)
}

/** Bytes as `12 KiB`, `1.5 MiB`. */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  const units = ['KiB', 'MiB', 'GiB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value >= 10 ? Math.round(value) : Math.round(value * 10) / 10} ${units[unit]}`
}

/**
 * What a file's diff depends on, short of its text: the diff is asked again
 * when the file's status or counts move, not on every recomputed summary.
 */
export function fileSignature(file: ChangedFileWire): string {
  return [file.status, file.old_path, file.added, file.removed, file.binary].join('|')
}
