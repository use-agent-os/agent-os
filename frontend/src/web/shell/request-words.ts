import { t } from '@/i18n'
import '@/i18n/en/webShell'
import type { MessageKey } from '@/i18n/types'
import { agentOfSessionKey } from '@/lib/session-panel/session-rows'
import type { Approval } from '@/services/approval-monitor'

// The one sentence at the head of a request: who wants what. It is true of the
// tool that asks and says no more than the console knows; a tool without a line of
// its own is named.

/** What the tools that can ask do, for those the console knows. */
const BY_TOOL: Record<string, MessageKey> = {
  exec_command: 'webShell.askCommand',
  background_process: 'webShell.askCommand',
  'shell.exec': 'webShell.askCommand',
  'shell.background': 'webShell.askCommand',
  execute_code: 'webShell.askCode',
  'code.exec': 'webShell.askCode',
  process: 'webShell.askInput',
  worktree_setup: 'webShell.askWorktree',
  install_skill_deps: 'webShell.askSkillDeps',
  read_file: 'webShell.askReadProtected',
  write_file: 'webShell.askWriteFile',
  'fs.write': 'webShell.askWriteFile',
  edit_file: 'webShell.askEditFile',
  'fs.edit': 'webShell.askEditFile',
  apply_patch: 'webShell.askPatch',
  'patch.apply': 'webShell.askPatch',
  git_commit: 'webShell.askCommit',
  'git.write': 'webShell.askGitWrite',
  env_set: 'webShell.askEnv',
  flow_run: 'webShell.askFlow',
  network: 'webShell.askNetwork',
  'network.http': 'webShell.askNetwork',
  'web.fetch': 'webShell.askNetwork',
}

/** What a coding agent (ACP) says its tool does, by the kind it names. */
const BY_KIND: Record<string, MessageKey> = {
  execute: 'webShell.askCommand',
  read: 'webShell.askRead',
  edit: 'webShell.askEdit',
  delete: 'webShell.askDelete',
  move: 'webShell.askMove',
  search: 'webShell.askSearch',
  fetch: 'webShell.askFetch',
  switch_mode: 'webShell.askSwitchMode',
}

export interface RequestSentence {
  /** Who asks: shown in bold where `text` has `WHO`. */
  who: string
  text: string
}

/** Stands for the name in a sentence, so it can be drawn apart from the rest. */
export const WHO = '\u0001'

/** A name as a part of a sentence: one line of sane length, without control or direction marks. */
export function clip(name: string, max: number): string {
  const chars = Array.from(name.replace(/[\p{Cc}\p{Cf}\s]+/gu, ' ').trim())
  return chars.length > max ? `${chars.slice(0, max - 1).join('')}…` : chars.join('')
}
const WHO_MAX = 40
const TOOL_MAX = 60

/** A sentence whose only gap is the name. */
export function askedBy(name: string, key: MessageKey): RequestSentence {
  return { who: clip(name, WHO_MAX), text: t(key as 'webShell.askCommand', { agent: WHO }) }
}

const text = (value: unknown): string => (typeof value === 'string' ? value : '')

export function requestSentence(item: Approval): RequestSentence {
  const params = (item.params ?? {}) as Record<string, unknown>
  const tool = clip(item.toolName || item.title || item.namespace || 'exec', TOOL_MAX)
  const plugin = clip(text(params.pluginId), TOOL_MAX)
  if (viaRpc(item)) {
    // The words are the caller's, so none of the lines that say what a tool does. An
    // agent's own connection cannot name an agent; the gateway binds it to its session.
    const name =
      (!item.agent && agentOfSessionKey(item.sessionKey ?? '')) || t('webShell.askerProgram')
    const who = clip(name, WHO_MAX)
    return item.namespace === 'plugin'
      ? { who, text: t('webShell.askPermissionsFor', { agent: WHO, plugin: plugin || tool }) }
      : { who, text: t('webShell.askTool', { agent: WHO, tool }) }
  }
  if (item.namespace === 'plugin' && params.source !== 'plugin_hook') {
    return askedBy(
      plugin ? t('webShell.askerPlugin', { plugin }) : t('webShell.askerSomePlugin'),
      'webShell.askPermissions',
    )
  }
  const who = clip(
    item.agent || agentOfSessionKey(item.sessionKey ?? '') || t('webShell.askerAgent'),
    WHO_MAX,
  )
  if (item.namespace === 'plugin') {
    return { who, text: t('webShell.askPluginHook', { agent: WHO, tool, plugin }) }
  }
  if (item.namespace === 'acp') {
    // Its `toolName` is the coding agent's own title, not a tool.
    return askedBy(who, own(BY_KIND, text(params.tool_kind)) ?? 'webShell.askSomeTool')
  }
  const known = own(BY_TOOL, tool)
  return known ? askedBy(who, known) : { who, text: t('webShell.askTool', { agent: WHO, tool }) }
}

/** Asked for over the gateway's API (`requestedVia`), not by a tool's own gate. */
function viaRpc(item: Approval): boolean {
  return (item.params as Record<string, unknown> | undefined)?.requestedVia === 'rpc'
}

/** The agent such a caller says it is or works for: a claim, never the sentence's name. */
export function claimedAgent(item: Approval): string {
  return viaRpc(item) ? clip(item.agent ?? '', WHO_MAX) : ''
}

/** Where a command runs and the variables it is given, as the gateway lists them. */
export function commandContext(item: Approval): string {
  const args = (item.args ?? {}) as Record<string, unknown>
  const env = args.env && typeof args.env === 'object' ? Object.entries(args.env) : []
  return [
    text(args.workdir) ? t('webShell.askedIn', { path: text(args.workdir) }) : '',
    env.length > 0
      ? t('webShell.askedWith', { vars: env.map(([k, v]) => `${k}=${String(v)}`).join('  ') })
      : '',
  ]
    .filter(Boolean)
    .join('\n')
}

/** The agent a subagent's coding agent asks for, as the gateway names it. */
export function askedFor(item: Approval): string {
  return item.namespace === 'acp'
    ? text((item.params as Record<string, unknown> | undefined)?.requested_by_agent)
    : ''
}

function own(table: Record<string, MessageKey>, key: string): MessageKey | undefined {
  return Object.hasOwn(table, key) ? table[key] : undefined
}
