// Paths a transcript mentions, and how one becomes a file in a Files view.
// No UI and no copy, so any console (and either transcript) can build on it:
// the parameters are structural, not a console's own item types.

export const RESOLVE_METHOD = 'workspace.files.resolve'

/** A tool call as far as path extraction needs it: its name and its arguments. */
export interface ToolCallLike {
  name: string
  /** The call's arguments as an object; anything else names no path. */
  args?: unknown
}

/** A transcript turn as far as `writtenFileCount` needs it. */
export interface TurnLike {
  items: readonly { kind: string }[]
}

/** File tools whose `path` argument names one workspace file or folder. */
const PATH_TOOLS: ReadonlySet<string> = new Set([
  'read_file',
  'write_file',
  'edit_file',
  'read_spreadsheet',
  'list_dir',
  'publish_artifact',
])
const PATCH_FILE = /^\*\*\* (?:Add|Update) File: (.+)$/gm
/** At most this many paths are offered per tool call. */
export const MAX_TOOL_PATHS = 5

/** Tools that change workspace files: the Files tab refreshes when one finishes. */
const WRITE_TOOLS: ReadonlySet<string> = new Set([
  'write_file',
  'edit_file',
  'apply_patch',
  'exec_command',
  'execute_code',
  'publish_artifact',
])

/** Whether a tool can change workspace files: a Files view refreshes when one finishes. */
export function isWriteTool(name: string): boolean {
  return WRITE_TOOLS.has(name)
}

/**
 * How many file-changing tool calls in `turns` have finished. An item counts
 * when it is a `toolCall` whose `state` is not `running`.
 */
export function writtenFileCount(turns: readonly TurnLike[]): number {
  let count = 0
  for (const turn of turns) {
    for (const item of turn.items) {
      if (item.kind !== 'toolCall') continue
      const call = item as { name?: unknown; state?: unknown }
      if (call.state !== 'running' && typeof call.name === 'string' && WRITE_TOOLS.has(call.name)) {
        count += 1
      }
    }
  }
  return count
}

/** The browser tool's name: its rows offer the Browser tab. */
export function isBrowserTool(name: string): boolean {
  return name === 'browser'
}

/** Every file a tool call wrote or read, as the model typed it (at most five). */
export function toolFilePaths(item: ToolCallLike): string[] {
  const args = (item.args && typeof item.args === 'object' ? item.args : {}) as Record<
    string,
    unknown
  >
  const found: string[] = []
  if (PATH_TOOLS.has(item.name) && typeof args.path === 'string' && args.path.trim()) {
    found.push(args.path.trim())
  }
  if (item.name === 'apply_patch' && typeof args.patch === 'string') {
    for (const match of args.patch.matchAll(PATCH_FILE)) {
      const path = match[1]!.trim()
      if (path && !found.includes(path)) found.push(path)
      if (found.length >= MAX_TOOL_PATHS) break
    }
  }
  return found.slice(0, MAX_TOOL_PATHS)
}

/**
 * A workspace-relative path the client can vouch for without asking the
 * gateway: relative, no `..`, no backslashes. Anything else needs the
 * gateway's `workspace.files.resolve`, which knows the root.
 */
export function plainRelativePath(raw: string): string | null {
  const text = raw.trim()
  if (!text || text.startsWith('/') || text.startsWith('~') || /^[A-Za-z]:/.test(text)) return null
  if (text.includes('\\')) return null
  const parts = text.split('/').filter((part) => part !== '' && part !== '.')
  if (parts.some((part) => part === '..')) return null
  return parts.join('/')
}

/** The path segment a file tool aliases the workspace root as (`/workspace/notes.md`). */
const WORKSPACE_SEGMENT = 'workspace'

/**
 * How to name a transcript path to a person: relative to the workspace when
 * that can be told without asking the gateway, else as the model typed it.
 * A plain relative path is already relative; an absolute one (or `~/…`)
 * becomes the tail after its last `workspace` segment, the gateway
 * resolver's own lexical rule for paths outside the root it knows. A label
 * only: what is opened is still the path as typed.
 */
export function workspacePathLabel(raw: string): string {
  const plain = plainRelativePath(raw)
  if (plain !== null) return plain || raw.trim()
  const text = raw.trim()
  if (text.includes('\\')) return text
  const parts = text.split('/').filter((part) => part !== '' && part !== '.')
  const at = parts.lastIndexOf(WORKSPACE_SEGMENT)
  if (at === -1) return text
  const tail = parts.slice(at + 1)
  if (tail.length === 0 || tail.includes('..')) return text
  return tail.join('/')
}

export interface ResolvedPath {
  path: string | null
  reason?: string
}

interface ResolveRpc {
  call<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T>
}

/**
 * Map a transcript path to the Files tab's form. A gateway that has
 * `workspace.files.resolve` answers (it can place absolute paths); one that
 * does not still opens plain relative paths.
 */
export async function resolveWorkspacePath(
  rpc: ResolveRpc,
  methods: readonly string[] | null,
  raw: string,
  agentId: string,
): Promise<ResolvedPath> {
  const local = plainRelativePath(raw)
  if (methods && !methods.includes(RESOLVE_METHOD)) {
    return local !== null ? { path: local } : { path: null, reason: 'outside' }
  }
  try {
    const body = await rpc.call<{ path?: unknown; reason?: unknown }>(RESOLVE_METHOD, {
      path: raw,
      agentId,
    })
    if (typeof body?.path === 'string') return { path: body.path }
    return { path: null, reason: typeof body?.reason === 'string' ? body.reason : 'outside' }
  } catch {
    return local !== null ? { path: local } : { path: null, reason: 'outside' }
  }
}
