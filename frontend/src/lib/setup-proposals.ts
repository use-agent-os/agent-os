/**
 * Pure view-model helpers for setup proposal cards, shared by the web console
 * and the desktop app. No React, no strings: each app words its own labels
 * (`t()` in the console, the desktop's catalog) over the structure here.
 */
import type {
  ProposalStatus,
  SetupChange,
  SetupOperation,
  SetupProposal,
} from '@/lib/setup-proposals-store'

/** What a card shows, derived from the stored status and the clock. */
export type ProposalState = ProposalStatus | 'stale'

export interface ProposalView {
  state: ProposalState
  /** Nothing left to decide, whatever the reason. */
  closed: boolean
  /** Milliseconds until a pending proposal expires (0 once it has). */
  remainingMs: number
  /** Applied, and the gateway has to restart before it takes effect. */
  restartRequired: boolean
  /** Why it did not apply (failed / stale), or the operator's reason (denied). */
  reason: string | null
}

/** The gateway's refusal code for a config that moved since the proposal was filed. */
const STALE_CODES = new Set(['stale_revision', 'setup.stale_revision'])

export function proposalView(proposal: SetupProposal, now: number): ProposalView {
  const remainingMs = Math.max(0, proposal.expiresAt - now)
  const error = proposal.result?.error
  let state: ProposalState = proposal.status
  if (state === 'pending' && remainingMs === 0) state = 'expired'
  if (state === 'failed' && error?.code && STALE_CODES.has(error.code)) state = 'stale'
  return {
    state,
    closed: state !== 'pending',
    remainingMs: state === 'pending' ? remainingMs : 0,
    restartRequired: state === 'applied' && proposal.result?.restartRequired === true,
    reason: error?.message ?? proposal.result?.reason ?? null,
  }
}

/** `m:ss` (or `h:mm:ss`) for a countdown; never negative. */
export function formatCountdown(ms: number): string {
  const total = Math.ceil(Math.max(0, ms) / 1000)
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  const ss = String(s).padStart(2, '0')
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`
}

/** Under this much time left the countdown reads as urgent. */
export const URGENT_MS = 5 * 60 * 1000

// ── the config diff ──────────────────────────────────────────────────────────

export type DiffMark = 'add' | 'remove' | 'change' | 'same'

export interface DiffLine {
  /** Dotted field name inside the entry (`subagents.allow_agents`). */
  key: string
  before: string | null
  after: string | null
  mark: DiffMark
}

export interface DiffEntry {
  path: string
  /** `agents` | `bindings` | `session_access` | … : the first path segment. */
  section: string
  /** The rest of the path (an agent id, a route), '' for a whole section. */
  subject: string
  kind: 'added' | 'removed' | 'changed'
  lines: DiffLine[]
}

function scalar(value: unknown): string {
  if (typeof value === 'string') return value
  if (value === null || value === undefined) return ''
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

/** Flatten a value into `key -> text` lines; lists of scalars read as `a, b`; empty values are dropped. */
export function flattenValue(value: unknown, prefix = ''): Map<string, string> {
  const out = new Map<string, string>()
  const visit = (v: unknown, key: string): void => {
    if (v === null || v === undefined) return
    if (Array.isArray(v)) {
      if (v.length === 0) return
      if (v.every((x) => x === null || typeof x !== 'object'))
        out.set(key, v.map(scalar).join(', '))
      else v.forEach((x, i) => visit(x, `${key}[${i}]`))
      return
    }
    if (typeof v === 'object') {
      for (const [k, x] of Object.entries(v as Record<string, unknown>)) {
        visit(x, key ? `${key}.${k}` : k)
      }
      return
    }
    out.set(key || 'value', scalar(v))
  }
  visit(value, prefix)
  return out
}

/** The readable diff of one change: only what differs for an entry that changes. */
export function diffEntry(change: SetupChange): DiffEntry {
  const dot = change.path.indexOf('.')
  const section = dot < 0 ? change.path : change.path.slice(0, dot)
  const subject = dot < 0 ? '' : change.path.slice(dot + 1)
  const before = flattenValue(change.before)
  const after = flattenValue(change.after)
  const created = change.before === null || change.before === undefined
  const removed = change.after === null || change.after === undefined
  const lines: DiffLine[] = []
  for (const key of new Set([...before.keys(), ...after.keys()])) {
    const b = before.get(key) ?? null
    const a = after.get(key) ?? null
    const mark: DiffMark = b === null ? 'add' : a === null ? 'remove' : a === b ? 'same' : 'change'
    // An entry that exists on both sides shows what moved; a new or removed one shows everything.
    if (mark === 'same' && !created && !removed) continue
    lines.push({ key, before: b, after: a, mark })
  }
  return {
    path: change.path,
    section,
    subject,
    kind: created ? 'added' : removed ? 'removed' : 'changed',
    lines,
  }
}

export function diffEntries(changes: readonly SetupChange[]): DiffEntry[] {
  return changes.map(diffEntry)
}

/** The exact diff as the gateway stored it, for the "raw" view. */
export function rawDiff(changes: readonly SetupChange[]): string {
  return JSON.stringify(changes, null, 2)
}

// ── operations, risks, affected ──────────────────────────────────────────────

/** One custom role of a `team.create`, as the card shows it. */
export interface TeamRole {
  id: string
  name: string
  description: string | null
  persona: string | null
  instructions: string | null
  skills: string[] | null
  model: string | null
  /** An emoji, an https URL or a workspace path: always shown as text, never loaded. */
  avatar: string | null
  /** The coordinator: it may hand work to every other role. */
  lead: boolean
}

export interface OperationLine {
  op: string
  /**
   * Field/value pairs, in the order the agent filed them. `written` is false for
   * a field of an agent operation that appears nowhere in the exact changes
   * (`role` only seeds files in the workspace): it must not read as a setting.
   */
  fields: Array<{ key: string; value: string; written: boolean }>
  /** A custom team's roles, coordinator first (empty for every other operation). */
  roles: TeamRole[]
  /** Long seed-file text (`persona`, `instructions`) shown folded, in full, not as chips. */
  texts: Array<{ key: string; text: string }>
}

/** Fields shown in their own block rather than as chips: a list of roles, a seed file's text. */
const BLOCK_FIELDS = new Set(['roles', 'persona', 'instructions'])

function text(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null
}

/** The custom roles of a `team.create`, coordinator first; `[]` for the preset team. */
export function teamRoles(operation: SetupOperation): TeamRole[] {
  if (operation.op !== 'team.create' || !Array.isArray(operation.roles)) return []
  const roles = operation.roles.filter(
    (r): r is Record<string, unknown> => typeof r === 'object' && r !== null,
  )
  const leadId = text(operation.coordinator) ?? text(roles[0]?.id)
  const all = roles.map((r): TeamRole => ({
    id: text(r.id) ?? '?',
    name: text(r.name) ?? text(r.id) ?? '?',
    description: text(r.description),
    persona: text(r.persona),
    instructions: text(r.instructions),
    skills: Array.isArray(r.skills) ? r.skills.map(String) : null,
    model: text(r.model),
    avatar: text(r.avatar),
    lead: text(r.id) === leadId,
  }))
  return [...all.filter((r) => r.lead), ...all.filter((r) => !r.lead)]
}

const KEYCAP = '\u20e3'
/** A keycap is only ever 0-9, # or *, an optional VS16, then the keycap mark. */
const KEYCAP_SEQUENCE = /[0-9#*]\ufe0f?\u20e3/gu
/** Tag characters only spell a subdivision flag: the black flag, tags, the cancel tag. */
const FLAG_SEQUENCE = /\u{1f3f4}[\u{e0020}-\u{e007e}]+\u{e007f}/gu
const TAGS = /[\u{e0020}-\u{e007f}]/u
/** A pictograph: a symbol, or one of the emoji Unicode files as punctuation. */
const PICTOGRAPH = /^[\p{So}\u203c\u2049\u3030\u303d]$/u
/** What only shapes an emoji: a skin tone, VS16, a mark, the joiner. */
const EMOJI_PART = /^[\p{Sk}\p{Mn}\p{Me}\u200d]$/u

/**
 * Whether an avatar is one short emoji (sequence) to draw rather than a URL, a path or text.
 * The same rule as the gateway's `is_emoji_avatar`: it starts with a pictograph, the rest is
 * only what emoji sequences are built from, ASCII only as a keycap's base (1️⃣), the keycap
 * mark only after one, and tag characters only inside a subdivision flag.
 */
export function isEmojiAvatar(avatar: string): boolean {
  const chars = [...avatar]
  const [first] = chars
  if (first === undefined || chars.length > 8 || EMOJI_PART.test(first)) return false
  let keycaps = 0
  const rest = avatar
    .replace(KEYCAP_SEQUENCE, () => {
      keycaps += 1
      return ''
    })
    .replace(FLAG_SEQUENCE, '\u{1f3f4}')
  if (TAGS.test(rest)) return false
  let pictograph = keycaps > 0
  for (const c of rest) {
    if (c < '\u0080' || c === KEYCAP) return false
    if (PICTOGRAPH.test(c)) {
      pictograph = true
    } else if (!EMOJI_PART.test(c)) {
      return false
    }
  }
  return pictograph
}

/** Operations whose fields are checked against the exact changes (the rest are shown as filed). */
const CHECKED_OPS = new Set(['agent.create', 'agent.set'])

export function operationLines(
  operations: readonly SetupOperation[],
  changes: readonly SetupChange[] = [],
): OperationLine[] {
  const inChanges = new Set<string>()
  for (const c of changes) {
    for (const v of flattenValue(c.after).values()) inChanges.add(v)
    for (const v of flattenValue(c.before).values()) inChanges.add(v)
  }
  return operations.map((operation) => {
    const { op, ...rest } = operation
    const chips = Object.fromEntries(Object.entries(rest).filter(([k]) => !BLOCK_FIELDS.has(k)))
    return {
      op,
      fields: [...flattenValue(chips)].map(([key, value]) => ({
        key,
        value,
        written:
          !CHECKED_OPS.has(op) ||
          changes.length === 0 ||
          key === 'agent_id' ||
          inChanges.has(value),
      })),
      roles: teamRoles(operation),
      texts: (['persona', 'instructions'] as const).flatMap((key) => {
        const value = text(rest[key])
        return value === null ? [] : [{ key, text: value }]
      }),
    }
  })
}

/** Settings that widen what an agent can do or reach: a new agent's block must not hide them. */
const SENSITIVE =
  /(^|\.)(tools|skills|workspace|agent_dir|model|permissions|sandbox|allow_\w+)(\.|\[|$)/

export function hasSensitiveLines(entry: DiffEntry): boolean {
  return entry.lines.some((l) => SENSITIVE.test(l.key) && l.mark !== 'same')
}

/** Who decided, in the words a card shows: a chat approver or the operator. */
export interface DecidedBy {
  channel: string | null
  sender: string | null
  viaCode: boolean
}

export function decidedByChannel(proposal: SetupProposal): DecidedBy | null {
  const by = proposal.decidedBy
  if (!by || (by.surface !== 'channel' && by.surface !== 'channel_code')) return null
  return {
    channel: by.channel ?? null,
    sender: by.senderId ?? null,
    viaCode: by.surface === 'channel_code',
  }
}

/**
 * The gateway applied it at once because the operator asked for it themself
 * (`decidedBy.surface === 'auto'`), and says from where.
 */
export interface AutoApplied {
  /** `console`, `desktop`, `cli` or `channel_dm`. */
  origin: string | null
}

export function autoApplied(proposal: SetupProposal): AutoApplied | null {
  const by = proposal.decidedBy
  if (!by || by.surface !== 'auto') return null
  return { origin: by.origin ?? null }
}

/**
 * Whether Undo is offered: an applied, ordinary proposal nobody undid yet that changed some
 * config. One that only wrote an agent's workspace files (`agent.persona.set`) has no Undo:
 * the gateway refuses it, since undoing would change nothing.
 */
export function canUndo(proposal: SetupProposal): boolean {
  return (
    proposal.status === 'applied' &&
    (proposal.kind ?? 'proposal') === 'proposal' &&
    !proposal.revertedBy &&
    proposal.changes.length > 0
  )
}

/** The agents an undo removed, whose workspace folders stay on disk (id -> path). */
export function keptWorkspaces(proposal: SetupProposal): Array<{ agentId: string; path: string }> {
  return Object.entries(proposal.result?.keptWorkspaces ?? {}).map(([agentId, path]) => ({
    agentId,
    path,
  }))
}

/** The paths an undo was refused over (`setup.revert_conflict` details), or []. */
export function revertConflicts(error: unknown): string[] {
  const list = (error as { details?: { conflicts?: unknown } } | null)?.details?.conflicts
  return Array.isArray(list) ? list.filter((x): x is string => typeof x === 'string') : []
}

/** Risk notes that must read as a warning: every one the gateway computes does. */
export function riskNotes(proposal: SetupProposal): string[] {
  return proposal.risks.filter((r) => typeof r === 'string' && r.trim() !== '')
}

// ── edit ─────────────────────────────────────────────────────────────────────

export interface EditTarget {
  agentId: string
  name: string
  description: string
  /** Fields the proposal sets that the agent form has no input for (`role`, `model`, ...). */
  notCarried: string[]
}

/** What the new-agent form takes from a request: the id and the name, nothing else. */
const FORM_FIELDS = new Set(['op', 'agent_id', 'name'])

/**
 * The existing form that matches the proposal, or null. Only a proposal that
 * is exactly one `agent.create` has a form to prefill (Settings → Agents → New
 * agent): with a second operation (a route, a team, a setting) the form would
 * hide part of what the agent asked for, so those are approved or denied as
 * filed. `notCarried` lists every field of the request the form has no input
 * for (`role`, `model`, `description`, ...).
 */
export function editTarget(proposal: SetupProposal): EditTarget | null {
  const [op, ...rest] = proposal.operations
  if (rest.length > 0 || !op || op.op !== 'agent.create') return null
  const agentId = typeof op.agent_id === 'string' ? op.agent_id : ''
  if (!agentId) return null
  return {
    agentId,
    name: typeof op.name === 'string' ? op.name : '',
    description: typeof op.description === 'string' ? op.description : '',
    notCarried: Object.keys(op).filter((k) => !FORM_FIELDS.has(k) && op[k] != null && op[k] !== ''),
  }
}

/** Proposals the requesting chat owns, newest last. */
export function proposalsForSession(
  items: Record<string, SetupProposal>,
  sessionKey: string,
): SetupProposal[] {
  return Object.values(items)
    .filter((p) => p.requester.sessionKey === sessionKey)
    .sort((a, b) => a.createdAt - b.createdAt)
}

/** The proposal id a `propose_setup` tool result names, or null. */
export function proposalIdFromToolResult(result: unknown): string | null {
  let body: unknown = result
  if (typeof body === 'string') {
    try {
      body = JSON.parse(body)
    } catch {
      return null
    }
  }
  const id = (body as { proposal_id?: unknown } | null)?.proposal_id
  return typeof id === 'string' && /^[\w-]{1,64}$/.test(id) ? id : null
}
