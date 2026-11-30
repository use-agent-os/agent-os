// The wire shapes of `checkpoints.summary` and `checkpoints.diff`
// (gateway/rpc_checkpoints.py) and the small derivations the Session tab
// makes from them. Pure.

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
