// Pure config helpers, first ported 1:1 from the retired console's config.js
// view (the line ranges cited below point into that source). RPC calls and
// rendering live in the web console's Settings editor (config-editor.ts,
// SaveBar.tsx and the sections under web/features/settings/); this module owns the pure derivations that drive the write surface: tab
// filtering, object flattening, grouping, the dotted-key value lookup, the
// dirty/no-op diff (the core of the sticky bar + save gating), value parsing +
// JSON validation, YAML serialisation and the diff/summary formatting.

import { t } from '@/i18n'
import '@/i18n/en/config'

/** The raw config object returned by config.get (a nested JSON tree). */
export type ConfigData = Record<string, unknown>

/** A single flattened leaf entry: [dotted key, value]. */
export type Entry = [string, unknown]

/** One editor section (form tab), matched to top-level keys by prefix. */
export interface TabDef {
  id: string
  label: string
  prefixes: string[]
}

// The legacy editor shipped six prefix-based tabs. The React control plane keeps
// that matching contract, but classifies the complete GatewayConfig surface so
// newly added runtime/safety/capability fields cannot silently disappear from
// Form mode. `other` is a forward-compatible catch-all for future top-level keys.
// `label` is a getter: a tab table is a module constant, so a label resolved
// here would freeze at module-evaluation time and keep the boot locale (#258).
export const TABS: readonly TabDef[] = [
  {
    id: 'core',
    get label() {
      return t('config.tabCore')
    },
    prefixes: [
      'general',
      'host',
      'port',
      'version',
      'debug',
      'workspace',
      'bootstrap',
      'state_dir',
      'config_path',
      'control_ui',
      'updates',
      'diagnostics',
    ],
  },
  {
    id: 'ai',
    get label() {
      return t('config.tabAi')
    },
    prefixes: [
      'provider',
      'model',
      'agent',
      'llm',
      'agentos_router',
      'prompt_cache',
      'thinking',
      'prompt',
      'agent_token_saving',
      'compaction',
      'context_budget',
      'context_overflow',
      'preflight_compact',
      'llm_timeout',
      'llm_request_timeout',
      'agent_runtime_timeout',
      'agent_iteration_timeout',
      'agent_tool_timeout',
      'agent_request_timeout',
      'agent_max_provider_retries',
      'agent_max_iterations',
      'agent_stream',
      'webui_stream',
      'agents',
      'agents_defaults',
      'subagents',
    ],
  },
  {
    id: 'memory',
    get label() {
      return t('config.tabMemory')
    },
    prefixes: ['memory'],
  },
  {
    id: 'capabilities',
    get label() {
      return t('config.tabCapabilities')
    },
    prefixes: [
      'tools',
      'skills',
      'attachments',
      'search',
      'image_generation',
      'audio',
      'browser',
      'mcp',
    ],
  },
  {
    id: 'connections',
    get label() {
      return t('config.tabConnections')
    },
    prefixes: [
      'channel',
      'channels',
      'telegram',
      'slack',
      'discord',
      'email',
      'messaging',
      'heartbeat',
    ],
  },
  {
    id: 'safety',
    get label() {
      return t('config.tabSafety')
    },
    prefixes: ['auth', 'cors', 'tls', 'permissions', 'safety', 'sandbox', 'rate_limit'],
  },
  {
    id: 'runtime',
    get label() {
      return t('config.tabRuntime')
    },
    prefixes: [
      'task_runtime',
      'log',
      'storage',
      'db',
      'cache',
      'ws_writer',
      'client_ws',
      'cron',
      'scheduler',
    ],
  },
  {
    id: 'other',
    get label() {
      return t('config.tabOther')
    },
    prefixes: [],
  },
]

// per-field help, keyed by config path. Falls back to a
// generic message.
function helpMap(): Record<string, string> {
  return {
    host: t('config.helpHost'),
    port: t('config.helpPort'),
    debug: t('config.helpDebug'),
    diagnostics_enabled: t('config.helpDiagnosticsEnabled'),
    log_file_enabled: t('config.helpLogFileEnabled'),
    log_level: t('config.helpLogLevel'),
    log_file_max_bytes: t('config.helpLogFileMaxBytes'),
    log_file_backup_count: t('config.helpLogFileBackupCount'),
    'agent_token_saving.tool_result_projection_max_inline_chars': t(
      'config.helpAgentTokenSavingToolResultProjectionMaxInlineChars',
    ),
    'agentos_router.enabled': t('config.helpAgentosRouterEnabled'),
    'agentos_router.rollout_phase': t('config.helpAgentosRouterRolloutPhase'),
    'agentos_router.strategy': t('config.helpAgentosRouterStrategy'),
    'agentos_router.judge_model': t('config.helpAgentosRouterJudgeModel'),
    'agentos_router.judge_provider': t('config.helpAgentosRouterJudgeProvider'),
    'agentos_router.judge_base_url': t('config.helpAgentosRouterJudgeBaseUrl'),
    'agentos_router.judge_api_key': t('config.helpAgentosRouterJudgeApiKey'),
    'agentos_router.judge_input_max_chars': t('config.helpAgentosRouterJudgeInputMaxChars'),
    'agentos_router.judge_short_circuit_enabled': t(
      'config.helpAgentosRouterJudgeShortCircuitEnabled',
    ),
    'agentos_router.judge_short_circuit_allowlist': t(
      'config.helpAgentosRouterJudgeShortCircuitAllowlist',
    ),
    'agentos_router.jev.api_key': t('config.helpAgentosRouterJevApiKey'),
    'agentos_router.jev.api_key_env': t('config.helpAgentosRouterJevApiKeyEnv'),
    'agentos_router.jev.base_url': t('config.helpAgentosRouterJevBaseUrl'),
    'agentos_router.jev.model': t('config.helpAgentosRouterJevModel'),
    'agentos_router.jev.input_max_chars': t('config.helpAgentosRouterJevInputMaxChars'),
    'agentos_router.jev.high_risk_threshold': t('config.helpAgentosRouterJevHighRiskThreshold'),
    'agentos_router.jev.timeout_seconds': t('config.helpAgentosRouterJevTimeoutSeconds'),
    'agentos_router.jev.short_circuit_enabled': t('config.helpAgentosRouterJevShortCircuitEnabled'),
    'agentos_router.jev.agentic_floor_enabled': t('config.helpAgentosRouterJevAgenticFloorEnabled'),
    'memory.embedding': t('config.helpMemoryEmbedding'),
    'memory.embedding.provider': t('config.helpMemoryEmbeddingProvider'),
    'memory.embedding.remote.api_key': t('config.helpMemoryEmbeddingRemoteApiKey'),
    'memory.embedding.remote.base_url': t('config.helpMemoryEmbeddingRemoteBaseUrl'),
    'memory.embedding.local.model': t('config.helpMemoryEmbeddingLocalModel'),
    'memory.embedding.local.onnx_dir': t('config.helpMemoryEmbeddingLocalOnnxDir'),
    'memory.retrieval_mode': t('config.helpMemoryRetrievalMode'),
    'memory.curated_memory_char_limit': t('config.helpMemoryCuratedMemoryCharLimit'),
    'memory.curated_user_char_limit': t('config.helpMemoryCuratedUserCharLimit'),
    'memory.inject_limit': t('config.helpMemoryInjectLimit'),
    'memory.provider.name': t('config.helpMemoryProviderName'),
    'memory.provider.mem0.llm_provider': t('config.helpMemoryProviderMem0LlmProvider'),
    'memory.provider.mem0.llm_model': t('config.helpMemoryProviderMem0LlmModel'),
    'memory.provider.mem0.llm_base_url': t('config.helpMemoryProviderMem0LlmBaseUrl'),
    'memory.provider.mem0.embedder_provider': t('config.helpMemoryProviderMem0EmbedderProvider'),
    'memory.provider.mem0.embedder_model': t('config.helpMemoryProviderMem0EmbedderModel'),
    'memory.provider.mem0.embedder_base_url': t('config.helpMemoryProviderMem0EmbedderBaseUrl'),
    'memory.provider.mem0.vector_store_path': t('config.helpMemoryProviderMem0VectorStorePath'),
    'sandbox.sandbox': t('config.helpSandboxSandbox'),
    'sandbox.security_grading': t('config.helpSandboxSecurityGrading'),
    'permissions.mode': t('config.helpPermissionsMode'),
    'permissions.default_mode': t('config.helpPermissionsLegacy'),
    'permissions.owner_dm_mode': t('config.helpPermissionsLegacy'),
    'permissions.cron_default_mode': t('config.helpPermissionsLegacy'),
    'prompt_cache.mode': t('config.helpPromptCacheMode'),
    context_budget_tokens: t('config.helpContextBudgetTokens'),
    context_overflow_policy: t('config.helpContextOverflowPolicy'),
    auth_mode: t('config.helpAuthMode'),
    'control_ui.allowed_origins': t('config.helpControlUiAllowedOrigins'),
    'control_ui.show_thinking': t('config.helpControlUiShowThinking'),
  }
}

/** — per-field help text; generic fallback when unknown. */
export function helpFor(key: string): string {
  const help = helpMap()
  if (key in help) return help[key]!
  return t('config.helpNone')
}

// max object levels to descend before falling back to a
// JSON-blob field. Top-level entries are depth 0, so three descents expose the
// depth-3 leaf memory.embedding.local.model; a 4th object level blobs out.
const FLATTEN_MAX_DEPTH = 3

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

/**
 * flatten object-valued entries into dotted-key leaf
 * fields. Recurse while the value is a plain object AND depth < the limit.
 * Arrays, null, and scalars are leaves; an empty object or an object still
 * nested at the depth limit is emitted whole (the JSON-blob field renders it).
 */
export function flattenEntries(entries: Entry[]): Entry[] {
  const out: Entry[] = []
  const walk = (key: string, value: unknown, depth: number): void => {
    if (isPlainObject(value) && depth < FLATTEN_MAX_DEPTH) {
      const keys = Object.keys(value)
      if (keys.length === 0) {
        out.push([key, value]) // empty object: keep as a JSON-blob leaf
        return
      }
      keys.forEach((childKey) => walk(`${key}.${childKey}`, value[childKey], depth + 1))
      return
    }
    out.push([key, value])
  }
  entries.forEach(([k, v]) => walk(k, v, 0))
  return out
}

/** — lowercased, JSON-stringified search haystack for a value. */
export function searchBlob(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value).toLowerCase()
    } catch {
      return ''
    }
  }
  return String(value).toLowerCase()
}

/**
 * the flattened leaf entries a tab collects: top-level keys
 * whose lowercased name matches any of the tab's prefixes (exact / prefix+dot /
 * prefix+underscore), flattened, then filtered by the (already-lowercased)
 * search text over key OR value.
 */
export function entriesForTab(config: ConfigData, tab: TabDef, searchText: string): Entry[] {
  const matches = (candidate: TabDef, key: string) => {
    const lk = key.toLowerCase()
    return candidate.prefixes.some(
      (p) => lk.startsWith(p + '.') || lk === p || lk.startsWith(p + '_'),
    )
  }
  const topLevel = Object.entries(config).filter(([k]) => {
    if (tab.id === 'search') return true
    if (tab.id === 'other') {
      return !TABS.some((candidate) => candidate.id !== 'other' && matches(candidate, k))
    }
    const lk = k.toLowerCase()
    return tab.prefixes.some((p) => lk.startsWith(p + '.') || lk === p || lk.startsWith(p + '_'))
  })
  return flattenEntries(topLevel).filter(([k, v]) => {
    if (!searchText) return true
    return k.toLowerCase().includes(searchText) || searchBlob(v).includes(searchText)
  })
}

/** A grouped bundle of leaf entries under a titled sub-section. */
export interface FieldGroup {
  id: string
  title: string
  entries: Entry[]
}

/** — the group id for a leaf: its top dotted segment, or the
 * bare key when the value is an object, else 'general'. */
export function groupIdForKey(k: string, v: unknown): string {
  if (k.includes('.')) return k.split('.')[0]!
  if (v && typeof v === 'object') return k
  return 'general'
}

/** — a group title: de-cased separators, title-cased words. */
export function groupTitle(id: string): string {
  if (id === 'general') return t('config.groupGeneral')
  const acronyms: Record<string, string> = {
    agentos: 'AgentOS',
    api: 'API',
    llm: 'LLM',
    mcp: 'MCP',
    ui: 'UI',
  }
  return id
    .replace(/[_-]/g, ' ')
    .split(' ')
    .map((word) => acronyms[word.toLowerCase()] || word.replace(/^\w/, (ch) => ch.toUpperCase()))
    .join(' ')
}

/** — bundle leaf entries into ordered groups (insertion order). */
export function groupEntries(entries: Entry[]): FieldGroup[] {
  const groups = new Map<string, FieldGroup>()
  entries.forEach(([k, v]) => {
    const id = groupIdForKey(k, v)
    if (!groups.has(id)) groups.set(id, { id, title: groupTitle(id), entries: [] })
    groups.get(id)!.entries.push([k, v])
  })
  return Array.from(groups.values())
}

/** — the field label: the dotted key with its group prefix
 * stripped (a flattened leaf reads `provider.name` under Memory). The full key
 * stays as the data key for save + masking. */
export function fieldLabel(k: string, groupId: string): string {
  if (groupId && groupId !== 'general' && k.startsWith(groupId + '.')) {
    return k.slice(groupId.length + 1)
  }
  return k
}

// Bind posture is CLI-only; version is distribution metadata; auth.token/password
// are environment/runtime owned. The RPC rejects or ignores writes to these
// fields, so the editor must never advertise them as saveable.
const READONLY_KEYS = new Set([
  'host',
  'port',
  'version',
  'config_path',
  'auth.token',
  'auth.password',
])

/** Is this key display-only because the RPC contract rejects writes? */
export function isReadonlyKey(k: string): boolean {
  return READONLY_KEYS.has(k)
}

// sensitive-key masking tests the FULL dotted key, so a nested
// leaf like memory.embedding.remote.api_key is still masked after flattening.
const SENSITIVE_KEY_RE = /key|token|secret|password|api_key/i

/** — does this key hold a secret (masked input + redacted preview)? */
export function isSensitiveKey(k: string): boolean {
  return SENSITIVE_KEY_RE.test(k)
}

/** The editor control kind for a leaf value. */
export type FieldKind = 'readonly' | 'boolean' | 'number' | 'object' | 'string'

/** — pick the editor control for a leaf: readonly (host/port)
 * wins, then boolean / number / object(JSON) by value type, else string. */
export function fieldKind(k: string, v: unknown): FieldKind {
  if (isReadonlyKey(k)) return 'readonly'
  if (typeof v === 'boolean') return 'boolean'
  if (typeof v === 'number') return 'number'
  if (typeof v === 'object' && v !== null) return 'object'
  return 'string'
}

/** — read the loaded config value at a (possibly dotted) leaf
 * key: a literal top-level key wins, else descend the dotted path. */
export function configValueAt(config: ConfigData, key: string): unknown {
  if (key in config) return config[key]
  let cur: unknown = config
  for (const part of key.split('.')) {
    if (cur !== null && typeof cur === 'object' && part in (cur as Record<string, unknown>)) {
      cur = (cur as Record<string, unknown>)[part]
    } else {
      return undefined
    }
  }
  return cur
}

/** The result of parsing a raw input value into its typed config value. */
export type ParseResult = { ok: true; value: unknown } | { ok: false }

/**
 * coerce a raw editor value to its typed config value.
 * boolean = the checkbox state; number = Number(text); json = JSON.parse (which
 * can fail → {ok:false}, the inline "Invalid JSON" gate); string passes through.
 */
export function parseFieldValue(
  type: 'boolean' | 'number' | 'json' | 'string',
  raw: string,
): ParseResult {
  if (type === 'boolean') return { ok: true, value: raw === 'true' || raw === 'on' || raw === '1' }
  if (type === 'number') return { ok: true, value: Number(raw) }
  if (type === 'json') {
    try {
      return { ok: true, value: JSON.parse(raw) }
    } catch {
      return { ok: false }
    }
  }
  return { ok: true, value: raw }
}

/** One dirty leaf: its loaded value and the pending new value. */
export interface DirtyEntry {
  old: unknown
  new: unknown
}

/** Form-mode dirty state: dotted key → { old, new }. */
export type DirtyMap = Record<string, DirtyEntry>

/** Invalid-JSON state: dotted key → true (blocks save while non-empty). */
export type InvalidJsonMap = Record<string, true>

/** The outcome of diffing a pending value against the loaded config. */
export type DirtyResult = { dirty: false } | { dirty: true; old: unknown; new: unknown }

/**
 * THE dirty/no-op derivation. Diff a pending leaf value
 * against the loaded config value: equal by reference OR by structural JSON is
 * a no-op (clears the dirty entry); anything else is dirty and carries the
 * old + new for the diff view. This is what gates the sticky bar and the save.
 */
export function computeDirty(config: ConfigData, key: string, newVal: unknown): DirtyResult {
  const oldVal = configValueAt(config, key)
  if (newVal === oldVal || JSON.stringify(newVal) === JSON.stringify(oldVal)) {
    return { dirty: false }
  }
  return { dirty: true, old: oldVal, new: newVal }
}

/** — the number of pending dirty leaves. */
export function dirtyCount(dirty: DirtyMap): number {
  return Object.keys(dirty).length
}

/** — is there any invalid-JSON leaf? (blocks form-mode save). */
export function hasInvalidJson(invalid: InvalidJsonMap): boolean {
  return Object.keys(invalid).length > 0
}

/** — the config.patch payload: { patches: { dottedKey: newValue } }. */
export function buildPatchPayload(dirty: DirtyMap): { patches: Record<string, unknown> } {
  const patches: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(dirty)) patches[k] = v.new
  return { patches }
}

/** — the config.apply payload: the edited YAML + the loaded
 * baseline the operator was shown (so the server diffs & persists only edits). */
export function buildApplyPayload(
  configYaml: string,
  baselineYaml: string,
): { config_yaml: string; baseline_yaml: string } {
  return { config_yaml: configYaml, baseline_yaml: baselineYaml }
}

type Plain = Record<string, unknown>

const isPlain = (value: unknown): value is Plain =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (Array.isArray(a) || Array.isArray(b)) {
    return (
      Array.isArray(a) &&
      Array.isArray(b) &&
      a.length === b.length &&
      a.every((item, i) => sameValue(item, b[i]))
    )
  }
  if (!isPlain(a) || !isPlain(b)) return false
  const keys = Object.keys(a)
  return (
    keys.length === Object.keys(b).length &&
    keys.every((key) => Object.hasOwn(b, key) && sameValue(a[key], b[key]))
  )
}

/** Null when this section has to be sent whole by the one above it. */
function sectionPatches(old: Plain, next: Plain, path: string): Plain | null {
  const patches: Plain = {}
  for (const key of new Set([...Object.keys(old), ...Object.keys(next)])) {
    if (Object.hasOwn(old, key) && Object.hasOwn(next, key) && sameValue(old[key], next[key]))
      continue
    if (!Object.hasOwn(next, key) || key === '' || key.includes('.')) return null
    const at = path ? `${path}.${key}` : key
    const before = old[key]
    const after = next[key]
    const inner = isPlain(before) && isPlain(after) ? sectionPatches(before, after, at) : null
    if (inner) Object.assign(patches, inner)
    else patches[at] = after
  }
  return patches
}

/**
 * The edit a YAML Save makes, as `config.patch` dot paths: only what differs
 * from the baseline the operator was shown. For a connection whose writes
 * are signed, where the sheet shows each setting (`config.apply` would be
 * the whole config, too long to read, or YAML text, which is not signed).
 *
 * A dot path cannot say "remove this key" or name a key with a dot in it,
 * so where either happens the nearest section above is sent whole, which
 * says both. Null when that section would be the whole document: a
 * top-level key was removed, or has a dot in its name.
 */
export function buildYamlPatches(baseline: unknown, config: unknown): Plain | null {
  if (!isPlain(baseline) || !isPlain(config)) return null
  return sectionPatches(baseline, config, '')
}

const SECRET_KEY_RE = /token|key|secret|password/i
const STR_TRUNC = 40

/** — a compact, secret-redacted preview of a value for the
 * object-field summary line. */
export function formatPreviewValue(key: string, value: unknown): string {
  if (SECRET_KEY_RE.test(key)) return '"***"'
  if (value === null) return 'null'
  if (value === undefined) return 'undefined'
  if (typeof value === 'boolean' || typeof value === 'number') return String(value)
  if (typeof value === 'string') {
    const trimmed = value.length > STR_TRUNC ? value.slice(0, STR_TRUNC - 1) + '…' : value
    return JSON.stringify(trimmed)
  }
  if (Array.isArray(value)) return `[${value.length}]`
  if (typeof value === 'object') return `{${Object.keys(value).length}}`
  return JSON.stringify(value)
}

/** — the one-line "JSON · …" summary shown on a collapsed
 * object/array field (with a redacted key/value preview). */
export function objectSummary(value: unknown): string {
  if (Array.isArray(value)) {
    const len = value.length
    if (len === 0) return 'JSON · empty list'
    const preview = value
      .slice(0, 2)
      .map((v) => formatPreviewValue('item', v))
      .join(', ')
    const more = len > 2 ? ', …' : ''
    return `JSON · ${len} ${len === 1 ? 'item' : 'items'} · [${preview}${more}]`
  }
  if (value && typeof value === 'object') {
    const keys = Object.keys(value as Record<string, unknown>)
    if (keys.length === 0) return 'JSON · empty object'
    const previewKeys = keys.slice(0, 2)
    const parts = previewKeys.map(
      (k) => `${k}: ${formatPreviewValue(k, (value as Record<string, unknown>)[k])}`,
    )
    const more = keys.length > previewKeys.length ? ', …' : ''
    return `JSON · ${keys.length} ${keys.length === 1 ? 'key' : 'keys'} · {${parts.join(', ')}${more}}`
  }
  return 'JSON · value'
}

/** — a JSON-encoded, 120-char-truncated diff value for the
 * sticky-bar diff rows. */
export function summariseDiffValue(v: unknown): string {
  const s = JSON.stringify(v)
  if (s === undefined) return String(v)
  return s.length > 120 ? s.slice(0, 117) + '…' : s
}

/**
 * A string YAML reads back as that same string when written bare: a plain
 * word of letters, digits and `_ . / -` that starts with a letter or `_`.
 * Everything else is written in double quotes, which is always right; the
 * list of what must be quoted (a number, a date, `1_000`, `0x1f`, `~`, a
 * leading `-`, a `: ` inside) is long and this does not try to know it.
 */
const YAML_PLAIN = /^[A-Za-z_][A-Za-z0-9_./-]*$/

/**
 * The words YAML 1.1 (the gateway's reader, PyYAML) reads as a boolean or as
 * nothing, in any case. `y` and `n` are in the YAML 1.1 list though PyYAML
 * leaves them alone; quoting them costs nothing.
 */
const YAML_WORDS = new Set(['true', 'false', 'yes', 'no', 'on', 'off', 'null', 'y', 'n'])

/**
 * A string as a YAML double-quoted scalar the gateway's reader gives back
 * unchanged. Not `JSON.stringify`: JSON leaves U+0085, U+2028 and U+2029 as
 * they are, which YAML folds as line breaks, and DEL and the C1 controls,
 * which the reader refuses; and it writes a character outside the BMP as two
 * `\u` escapes, which the reader does not join. Printable text in any script
 * stays as written.
 */
function yamlQuoted(text: string): string {
  let out = '"'
  for (const char of text) {
    const code = char.codePointAt(0)!
    if (char === '"') out += '\\"'
    else if (char === '\\') out += '\\\\'
    else if (char === '\n') out += '\\n'
    else if (char === '\t') out += '\\t'
    else if (char === '\r') out += '\\r'
    else if (code >= 0x20 && code <= 0x7e) out += char
    else if (
      (code >= 0xa1 && code <= 0xd7ff && code !== 0x2028 && code !== 0x2029) ||
      (code >= 0xe000 && code <= 0xfffd && code !== 0xfeff) ||
      code >= 0x10000
    )
      out += char
    else if (code <= 0xff) out += `\\x${code.toString(16).padStart(2, '0')}`
    else out += `\\u${code.toString(16).padStart(4, '0')}`
  }
  return out + '"'
}

/** A string, bare when that is safe and quoted when it is not. Also a key. */
function yamlString(text: string): string {
  return YAML_PLAIN.test(text) && !YAML_WORDS.has(text.toLowerCase()) ? text : yamlQuoted(text)
}

/**
 * A number as YAML reads a number. The reader takes an exponent only after
 * a decimal point (`1e+21` is a string to it, `1.0e+21` a number), and
 * refuses a bare whole number past 2^53, which JavaScript no longer holds
 * exactly anyway: that one is written as the float it already is.
 */
function yamlNumber(value: number): string {
  if (Number.isNaN(value)) return '.nan'
  if (!Number.isFinite(value)) return value > 0 ? '.inf' : '-.inf'
  const text =
    Number.isInteger(value) && !Number.isSafeInteger(value) ? value.toExponential() : String(value)
  return /e/.test(text) && !/\./.test(text) ? text.replace('e', '.0e') : text
}

function yamlScalar(value: unknown): string | null {
  if (value === null || value === undefined) return 'null'
  if (typeof value === 'boolean') return String(value)
  if (typeof value === 'number') return yamlNumber(value)
  if (typeof value === 'string') return yamlString(value)
  if (Array.isArray(value)) return value.length === 0 ? '[]' : null
  if (typeof value === 'object') return Object.keys(value).length === 0 ? '{}' : null
  return yamlQuoted(String(value))
}

/** The lines of a list or an object that holds something, at one depth. */
function yamlBlock(value: unknown[] | Record<string, unknown>, depth: number): string[] {
  const pad = '  '.repeat(depth)
  const lines: string[] = []
  if (Array.isArray(value)) {
    for (const item of value) {
      const scalar = yamlScalar(item)
      if (scalar !== null) {
        lines.push(`${pad}- ${scalar}`)
        continue
      }
      // What an item holds starts on the dash's own line: its block sits two
      // columns in, which is the width of "- ".
      const inner = yamlBlock(item as unknown[] | Record<string, unknown>, depth + 1)
      lines.push(`${pad}- ${inner[0]!.slice(pad.length + 2)}`, ...inner.slice(1))
    }
    return lines
  }
  for (const [key, item] of Object.entries(value)) {
    const scalar = yamlScalar(item)
    if (scalar !== null) lines.push(`${pad}${yamlString(key)}: ${scalar}`)
    else
      lines.push(
        `${pad}${yamlString(key)}:`,
        ...yamlBlock(item as unknown[] | Record<string, unknown>, depth + 1),
      )
  }
  return lines
}

/**
 * A config as YAML text: the YAML mode's starting text, and the baseline it
 * sends with what was edited. Dependency-free. Whatever the gateway's reader
 * (`_parse_config_text` in `gateway/rpc_config.py`, YAML 1.1) makes of this
 * text is the value it was written from; `tests/fixtures/config_yaml` holds
 * both sides to that. A scalar is its own text; an object or a list is a
 * block with no line break before or after it.
 */
export function objToYaml(obj: unknown, indent = 0): string {
  const scalar = yamlScalar(obj)
  if (scalar !== null) return scalar
  return yamlBlock(obj as unknown[] | Record<string, unknown>, indent).join('\n')
}
