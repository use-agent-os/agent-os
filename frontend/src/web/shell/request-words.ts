import { t, tPlural } from '@/i18n'
import '@/i18n/en/webShell'
import type { MessageKey } from '@/i18n/types'
import { looksSecret, namesSecret } from '@/lib/credential-name'
import { agentOfSessionKey } from '@/lib/session-panel/session-rows'
import type { Approval } from '@/services/approval-monitor'
import { drawLine } from './drawn-text'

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
const SESSION_MAX = 80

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
    // The words are the caller's, the agent and the session too: none of the lines that
    // say what a tool does, and no name but the tool's (`callerClaims` has the others).
    const who = t('webShell.askerProgram')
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
export function viaRpc(item: Approval): boolean {
  return (item.params as Record<string, unknown> | undefined)?.requestedVia === 'rpc'
}

/** What such a caller says of itself, each marked as its word. */
export function callerClaims(item: Approval): string[] {
  if (!viaRpc(item)) return []
  return [
    item.agent ? t('webShell.askedClaim', { agent: clip(item.agent, WHO_MAX) }) : '',
    item.sessionKey
      ? t('webShell.askedClaimSession', { session: clip(item.sessionKey, SESSION_MAX) })
      : '',
  ].filter(Boolean)
}

const whole = (value: unknown): string =>
  typeof value === 'string' ? value : (JSON.stringify(value) ?? '')

/** One line below a command: its folder, or a variable. */
export interface ContextLine {
  text: string
  /** Shown in its place until it is asked for, and the variable's name for the button. */
  masked?: { text: string; name: string }
}

/**
 * Where a command runs and the variables it is given, as the gateway lists them. Masked
 * is only a value that looks like a secret under a name that says so.
 */
export function commandContext(item: Approval): ContextLine[] {
  const args = (item.args ?? {}) as Record<string, unknown>
  const env = args.env && typeof args.env === 'object' ? Object.entries(args.env) : []
  const lines = env.map(([key, of]): ContextLine => {
    const name = drawLine(key)
    const value = whole(of)
    const line = { text: `${name}=${drawLine(value)}` }
    if (!namesSecret(key) || !looksSecret(value)) return line
    const count = Array.from(value).length
    const hidden = tPlural('webShell.askedMasked', count, { name })
    return { ...line, masked: { text: hidden, name: clip(name, TOOL_MAX) } }
  })
  if (text(args.workdir)) {
    lines.unshift({ text: t('webShell.askedIn', { path: drawLine(text(args.workdir)) }) })
  }
  return lines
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
