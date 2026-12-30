import { t, type MessageKey } from '@/i18n'
import '@/i18n/en/webGithub'
import { hasReadyChange } from '@/lib/attention-inbox'
import type { ActivityState } from '@/views/activity/StatusGlyph'
import type { WorkEvent, WorkTicket } from '@/lib/protocol/work.generated'
import type { WorkChange, WorkChangeChecks } from '@/lib/protocol/work_change.generated'
import { plain } from './logic'

// Every fixed word the gateway answers `work.*` with, and its text.
//
// `tests/test_console_work_words.py` reads the words out of the gateway's
// source and compares them with the keys of the tables here, so a word added
// there without a text here fails. Keep the tables literal: `word: {…}` or
// `word: '…'`, one entry per word.

/**
 * What an edit of *setting* needs before the gateway uses it. These are the
 * owner's settings: an edit of the config file is held until `config reload`,
 * also across a restart, and `[work]` is read at the start alone.
 */
export function approvalFor(setting: string | null | undefined): 'restart' | 'reload' | null {
  if (!setting) return null
  if (setting.startsWith('work.')) return 'restart'
  return setting === 'tools' || setting === 'workspace_strict' ? 'reload' : null
}

/** Why something is held back, what to do, and the setting that decides it. */
export interface Fix {
  title: MessageKey
  fix: MessageKey
  setting?: string
  /** What to run on the gateway's machine. */
  command?: string
  /** The gateway takes no notice of a fix before it restarts. */
  restart?: true
}

/** `work.status` `reason`: why nothing is read or run right now. */
export const HOLD_WORDS: Record<string, Fix> = {
  disabled: {
    title: 'webGithub.holdDisabled',
    fix: 'webGithub.holdDisabledFix',
    setting: 'work.enabled',
  },
  agent_missing: {
    title: 'webGithub.holdAgentMissing',
    fix: 'webGithub.holdAgentMissingFix',
    setting: 'work.agent_id',
  },
  agent_is_main: {
    title: 'webGithub.holdAgentIsMain',
    fix: 'webGithub.holdAgentIsMainFix',
    setting: 'work.agent_id',
  },
  agent_is_trading: {
    title: 'webGithub.holdAgentIsTrading',
    fix: 'webGithub.holdAgentIsTradingFix',
    setting: 'work.agent_id',
  },
  agent_unknown: {
    title: 'webGithub.holdAgentUnknown',
    fix: 'webGithub.holdAgentUnknownFix',
    setting: 'work.agent_id',
  },
  workspace_not_strict: {
    title: 'webGithub.holdWorkspaceNotStrict',
    fix: 'webGithub.holdWorkspaceNotStrictFix',
    setting: 'workspace_strict',
  },
  workspace_not_dedicated: {
    title: 'webGithub.holdWorkspaceNotDedicated',
    fix: 'webGithub.holdWorkspaceNotDedicatedFix',
    setting: 'agents.workspace',
  },
  provider_has_own_tools: {
    title: 'webGithub.holdProviderHasOwnTools',
    fix: 'webGithub.holdProviderHasOwnToolsFix',
    setting: 'agents.provider',
  },
  external_memory: {
    title: 'webGithub.holdExternalMemory',
    fix: 'webGithub.holdExternalMemoryFix',
    setting: 'memory.provider.name',
  },
  agent_has_skills: {
    title: 'webGithub.holdAgentHasSkills',
    fix: 'webGithub.holdAgentHasSkillsFix',
    setting: 'agents.skills',
  },
  tools_reduced: {
    title: 'webGithub.holdToolsReduced',
    fix: 'webGithub.holdToolsReducedFix',
    setting: 'tools',
  },
  repo_missing: {
    title: 'webGithub.holdRepoMissing',
    fix: 'webGithub.holdRepoMissingFix',
    setting: 'work.github.repo',
  },
  gh_config_dir_missing: {
    title: 'webGithub.holdGhConfigDirMissing',
    fix: 'webGithub.holdGhConfigDirMissingFix',
    setting: 'work.github.gh_config_dir',
  },
  gh_config_dir_not_found: {
    title: 'webGithub.holdGhConfigDirNotFound',
    fix: 'webGithub.holdGhConfigDirNotFoundFix',
    setting: 'work.github.gh_config_dir',
  },
  gh_config_dir_not_protected: {
    title: 'webGithub.holdGhConfigDirNotProtected',
    fix: 'webGithub.holdGhConfigDirNotProtectedFix',
    setting: 'work.github.gh_config_dir',
  },
  account_id_missing: {
    title: 'webGithub.holdAccountIdMissing',
    fix: 'webGithub.holdAccountIdMissingFix',
    setting: 'work.github.account_id',
  },
  nobody_allowed: {
    title: 'webGithub.holdNobodyAllowed',
    fix: 'webGithub.holdNobodyAllowedFix',
    setting: 'work.github.allowed_users',
  },
  own_account_allowed: {
    title: 'webGithub.holdOwnAccountAllowed',
    fix: 'webGithub.holdOwnAccountAllowedFix',
    setting: 'work.github.allowed_users',
  },
  gh_not_found: { title: 'webGithub.holdGhNotFound', fix: 'webGithub.holdGhNotFoundFix' },
  restart_needed: {
    title: 'webGithub.holdRestartNeeded',
    fix: 'webGithub.holdRestartNeededFix',
    command: 'agentos gateway restart',
    restart: true,
  },
  start_failed: {
    title: 'webGithub.holdStartFailed',
    fix: 'webGithub.holdStartFailedFix',
    command: 'agentos gateway restart',
    restart: true,
  },
  check_failed: { title: 'webGithub.holdCheckFailed', fix: 'webGithub.holdCheckFailedFix' },
  safe_mode: { title: 'webGithub.holdSafeMode', fix: 'webGithub.holdSafeModeFix' },
}

/**
 * Why changes of the code are held: `work.status` `change.reason`, and the `reason`
 * of a decision refused with `work.change_held`.
 */
export const CHANGE_HOLD_WORDS: Record<string, Fix> = {
  disabled: {
    title: 'webGithub.changeDisabled',
    fix: 'webGithub.changeDisabledFix',
    setting: 'work.change.enabled',
  },
  not_available: {
    title: 'webGithub.changeNotAvailable',
    fix: 'webGithub.changeNotAvailableFix',
  },
  repository_changed: {
    title: 'webGithub.changeRepository',
    fix: 'webGithub.changeRepositoryFix',
    setting: 'work.github.repo',
  },
  change_nobody_allowed: {
    title: 'webGithub.changeNobodyAllowed',
    fix: 'webGithub.changeNobodyAllowedFix',
    setting: 'work.change.allowed_users',
  },
  change_user_cannot_ask: {
    title: 'webGithub.changeUserCannotAsk',
    fix: 'webGithub.changeUserCannotAskFix',
    setting: 'work.change.allowed_users',
  },
  check_command_missing: {
    title: 'webGithub.changeCheckMissing',
    fix: 'webGithub.changeCheckMissingFix',
    setting: 'work.change.check_command',
  },
  check_path_refused: {
    title: 'webGithub.changeCheckPath',
    fix: 'webGithub.changeCheckPathFix',
    setting: 'work.change.check_read_paths',
  },
  change_tools_reduced: {
    title: 'webGithub.changeToolsReduced',
    fix: 'webGithub.changeToolsReducedFix',
    setting: 'tools',
  },
  git_not_found: { title: 'webGithub.changeGitNotFound', fix: 'webGithub.changeGitNotFoundFix' },
  cannot_confine: {
    title: 'webGithub.changeCannotConfine',
    fix: 'webGithub.changeCannotConfineFix',
  },
}

/** `work.status` `lastError`: why the last read failed. */
export const ERROR_WORDS: Record<string, Fix> = {
  account_mismatch: {
    title: 'webGithub.errAccountMismatch',
    fix: 'webGithub.errAccountMismatchFix',
    setting: 'work.github.account_id',
  },
  not_signed_in: {
    title: 'webGithub.errNotSignedIn',
    fix: 'webGithub.errNotSignedInFix',
    setting: 'work.github.gh_config_dir',
  },
  rate_limited: {
    title: 'webGithub.errRateLimited',
    fix: 'webGithub.errRateLimitedFix',
    setting: 'work.github.poll_seconds',
  },
  forbidden: { title: 'webGithub.errForbidden', fix: 'webGithub.errForbiddenFix' },
  not_found: {
    title: 'webGithub.errNotFound',
    fix: 'webGithub.errNotFoundFix',
    setting: 'work.github.repo',
  },
  rejected: {
    title: 'webGithub.errRejected',
    fix: 'webGithub.errRejectedFix',
    setting: 'work.github.repo',
  },
  repository_moved: {
    title: 'webGithub.errRepositoryMoved',
    fix: 'webGithub.errRepositoryMovedFix',
    setting: 'work.github.repo',
  },
  unreachable: { title: 'webGithub.errUnreachable', fix: 'webGithub.errUnreachableFix' },
  timed_out: { title: 'webGithub.errTimedOut', fix: 'webGithub.errTimedOutFix' },
  gh_not_runnable: { title: 'webGithub.errGhNotRunnable', fix: 'webGithub.errGhNotRunnableFix' },
  answer_too_large: {
    title: 'webGithub.errAnswerTooLarge',
    fix: 'webGithub.errAnswerTooLargeFix',
  },
  unexpected_answer: {
    title: 'webGithub.errUnexpectedAnswer',
    fix: 'webGithub.errUnexpectedAnswerFix',
  },
  thread_locked: { title: 'webGithub.errThreadLocked', fix: 'webGithub.errThreadLockedFix' },
  thread_moved: { title: 'webGithub.errThreadMoved', fix: 'webGithub.errThreadMovedFix' },
  thread_too_long: { title: 'webGithub.errThreadTooLong', fix: 'webGithub.errThreadTooLongFix' },
  // Never of a read: of a change that was approved, on its ticket.
  push_failed: { title: 'webGithub.errPushFailed', fix: 'webGithub.errPushFailedFix' },
  publish_error: { title: 'webGithub.errPublish', fix: 'webGithub.errPublishFix' },
  internal: { title: 'webGithub.errInternal', fix: 'webGithub.errInternalFix' },
}

/** A ticket's `stage`. */
export const STAGE_WORDS: Record<WorkTicket['stage'], MessageKey> = {
  queued: 'webGithub.stageQueued',
  running: 'webGithub.stageRunning',
  replying: 'webGithub.stageReplying',
  answered: 'webGithub.stageAnswered',
  needs_you: 'webGithub.stageNeedsYou',
  stopped: 'webGithub.stageStopped',
}

/** Why a ticket is where it is, the next step in a few words, and in full. */
interface TicketWord {
  why: MessageKey
  /** The run, its change or its reply came to nothing: a failure, not a question to the owner. */
  failed?: true
  do?: MessageKey
  next: MessageKey
}

/**
 * A ticket's `stageReason` where it waits for the owner or the gateway ended it:
 * why, and what the owner can do. While a ticket is `replying` the reason is an
 * error or a hold word instead: `replyTrouble`.
 */
export const TICKET_WORDS: Record<string, TicketWord> = {
  timed_out: {
    why: 'webGithub.whyTimedOut',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextSession',
  },
  run_failed: {
    why: 'webGithub.whyRunFailed',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextRunFailed',
  },
  no_answer: {
    why: 'webGithub.whyNoAnswer',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextSession',
  },
  interrupted: {
    why: 'webGithub.whyInterrupted',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextInterrupted',
  },
  sender_not_allowed: {
    why: 'webGithub.whyAskerNotAllowed',
    do: 'webGithub.doAskAllowed',
    next: 'webGithub.nextAskerNotAllowed',
  },
  reply_not_sent: {
    why: 'webGithub.whyReplyNotSent',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextSession',
  },
  // The same end, when the gateway stopped before it could note it.
  delivery_timeout: {
    why: 'webGithub.whyReplyNotSent',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextSession',
  },
  reply_thread_locked: {
    why: 'webGithub.whyReplyThreadLocked',
    failed: true,
    do: 'webGithub.doUnlockThread',
    next: 'webGithub.nextLocked',
  },
  reply_not_found: {
    why: 'webGithub.whyReplyNotFound',
    failed: true,
    do: 'webGithub.doStopGone',
    next: 'webGithub.nextAsk',
  },
  reply_rejected: {
    why: 'webGithub.whyReplyRejected',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextSession',
  },
  reply_thread_moved: {
    why: 'webGithub.whyReplyThreadMoved',
    failed: true,
    do: 'webGithub.doStopMoved',
    next: 'webGithub.nextMoved',
  },
  posted_as_other_account: {
    why: 'webGithub.whyPostedAsOther',
    do: 'webGithub.doLookReply',
    next: 'webGithub.nextPostedAsOther',
  },
  // A change of the code.
  change_ready: { why: 'webGithub.whyChangeReady', next: 'webGithub.nextChangeReady' },
  change_not_allowed: {
    why: 'webGithub.whyChangerNotAllowed',
    next: 'webGithub.nextChangerNotAllowed',
  },
  no_change: {
    why: 'webGithub.whyNoChange',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextChangeFailed',
  },
  change_too_large: {
    why: 'webGithub.whyChangeTooLarge',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextChangeFailed',
  },
  change_not_reviewable: {
    why: 'webGithub.whyChangeNotReviewable',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextChangeFailed',
  },
  repository_too_large: {
    why: 'webGithub.whyRepositoryTooLarge',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextChangeFailed',
  },
  fetch_failed: {
    why: 'webGithub.whyFetchFailed',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextChangeFailed',
  },
  change_has_link: {
    why: 'webGithub.whyHasLink',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextHasLink',
  },
  change_has_submodule: {
    why: 'webGithub.whyHasSubmodule',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextHasSubmodule',
  },
  change_has_repository: {
    why: 'webGithub.whyHasRepository',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextHasRepository',
  },
  change_has_special_file: {
    why: 'webGithub.whyHasSpecialFile',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextHasSpecialFile',
  },
  change_has_binary: {
    why: 'webGithub.whyHasBinary',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextHasBinary',
  },
  change_has_lfs_pointer: {
    why: 'webGithub.whyHasLfsPointer',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextHasLfsPointer',
  },
  change_has_forbidden_name: {
    why: 'webGithub.whyHasForbiddenName',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextHasForbiddenName',
  },
  change_path_too_long: {
    why: 'webGithub.whyPathTooLong',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextPathTooLong',
  },
  change_check_not_confined: {
    why: 'webGithub.whyNotConfined',
    failed: true,
    do: 'webGithub.doCheckConfined',
    next: 'webGithub.nextNotConfined',
  },
  change_commit_gone: {
    why: 'webGithub.whyCommitGone',
    failed: true,
    do: 'webGithub.doStartOver',
    next: 'webGithub.nextCommitGone',
  },
  change_public_unknown: {
    why: 'webGithub.whyPublicUnknown',
    failed: true,
    do: 'webGithub.doAsk',
    next: 'webGithub.nextPublicUnknown',
  },
  change_pull_unusable: {
    why: 'webGithub.whyPullUnusable',
    failed: true,
    do: 'webGithub.doStartOver',
    next: 'webGithub.nextPullUnusable',
  },
  publish_branch_moved: {
    why: 'webGithub.whyBranchMoved',
    failed: true,
    do: 'webGithub.doStartOver',
    next: 'webGithub.nextBranchMoved',
  },
  publish_pull_closed: {
    why: 'webGithub.whyPullClosed',
    failed: true,
    do: 'webGithub.doPullClosed',
    next: 'webGithub.nextPullClosed',
  },
  publish_fork_refused: {
    why: 'webGithub.whyForkRefused',
    failed: true,
    next: 'webGithub.nextNotPublished',
  },
  publish_login_unusable: {
    why: 'webGithub.whyLoginUnusable',
    failed: true,
    next: 'webGithub.nextLoginUnusable',
  },
  publish_refused: {
    why: 'webGithub.whyPublishRefused',
    failed: true,
    next: 'webGithub.nextNotPublished',
  },
  publish_workflow_refused: {
    why: 'webGithub.whyWorkflowRefused',
    failed: true,
    next: 'webGithub.nextWorkflowRefused',
  },
  publish_not_done: {
    why: 'webGithub.whyPublishNotDone',
    failed: true,
    next: 'webGithub.nextNotPublished',
  },
  publish_not_as_approved: {
    why: 'webGithub.whyNotAsApproved',
    failed: true,
    next: 'webGithub.nextNotAsApproved',
  },
  // These never wait for the owner: two are over, two go on by themselves.
  change_discarded: {
    why: 'webGithub.whyChangeDiscarded',
    next: 'webGithub.nextChangeDiscarded',
  },
  change_held: { why: 'webGithub.whyChangeHeld', next: 'webGithub.nextChangeHeld' },
  // On a version only: its ticket goes on.
  change_put_back: { why: 'webGithub.whyPutBack', next: 'webGithub.nextPutBack' },
  agent_changed: { why: 'webGithub.whyAgentChanged', next: 'webGithub.nextAgentChanged' },
  repository_changed: { why: 'webGithub.whyRepositoryChanged', next: 'webGithub.nextRepository' },
}

/** An event's `decision`. */
export const DECISION_WORDS: Record<WorkEvent['decision'], MessageKey> = {
  accepted: 'webGithub.decidedAccepted',
  joined: 'webGithub.decidedJoined',
  would_accept: 'webGithub.decidedWouldAccept',
  refused: 'webGithub.decidedRefused',
}

/** An event's `reason`: why it was decided so. */
export const REASON_WORDS: Record<string, MessageKey> = {
  direct_mention: 'webGithub.whyDirectMention',
  follow_up: 'webGithub.whyFollowUp',
  context: 'webGithub.whyContext',
  allowed_person_without_mention: 'webGithub.whyWouldAccept',
  not_a_person: 'webGithub.whyNotAPerson',
  sender_not_allowed: 'webGithub.whySenderNotAllowed',
  edited_by_other: 'webGithub.whyEditedByOther',
  daily_limit: 'webGithub.whyDailyLimit',
  comment_gone: 'webGithub.whyCommentGone',
  change_request: 'webGithub.whyChangeRequest',
  owner_note: 'webGithub.whyOwnerNote',
  change_not_allowed: 'webGithub.whyChangeNotAllowed',
  change_daily_limit: 'webGithub.whyChangeDailyLimit',
  change_in_pull_request: 'webGithub.whyChangeInPull',
}

/** A change's `state`. */
export const CHANGE_STATE_WORDS: Record<WorkChange['state'], MessageKey> = {
  writing: 'webGithub.changeWriting',
  ready: 'webGithub.changeReady',
  approved: 'webGithub.changeApproved',
  published: 'webGithub.changePublished',
  discarded: 'webGithub.changeDiscarded',
  superseded: 'webGithub.changeSuperseded',
  failed: 'webGithub.changeFailed',
}

/**
 * Whether anything of a change is public. A pushed commit stays in the agent's fork,
 * also when no pull request came of it, so this never follows from the `state`. Once a
 * change was approved, only what is noted is certain: a push or a draft that is not may
 * just be missing.
 */
export function publicText(
  change: Pick<WorkChange, 'approvedAt' | 'pushedAt' | 'pull' | 'head' | 'repo'>,
): string {
  const { approvedAt, pushedAt, pull, head, repo } = change
  if (approvedAt == null && pushedAt == null) return t('webGithub.changeNotPublic')
  const commit = t(pushedAt == null ? 'webGithub.changeMayBePublic' : 'webGithub.changePublic')
  if (pull || !head) return commit
  const branch = plain(`${head.owner}:${head.branch}`)
  return `${commit} ${t('webGithub.draftMayBeOpen', { repo: plain(repo), branch })}`
}

/** How the check of a change ended, from the gateway's record of it. */
export const CHECK_WORDS: Record<WorkChangeChecks['state'], MessageKey> = {
  passed: 'webGithub.checkPassed',
  failed: 'webGithub.checkFailed',
  timed_out: 'webGithub.checkTimedOut',
  not_started: 'webGithub.checkNotStarted',
}

/** What to look at twice in a changed file: its `flags`. */
export const FLAG_WORDS: Record<string, MessageKey> = {
  automation: 'webGithub.flagAutomation',
  agent_rules: 'webGithub.flagAgentRules',
  executable: 'webGithub.flagExecutable',
  hidden_text: 'webGithub.flagHiddenText',
}

/** *table*'s entry for *word*, never one inherited from `Object`. */
function entry<T>(table: Record<string, T>, word: string | null | undefined): T | undefined {
  return word != null && Object.hasOwn(table, word) ? table[word] : undefined
}

export interface FixText {
  title: string
  fix: string
  setting: string | null
  command: string | null
  restart: boolean
  /** The gateway's own words, when they say more than the text does. */
  detail: string | null
}

function fixText(found: Fix | undefined, word: string, detail: string | null): FixText {
  if (!found) {
    return {
      title: t('webGithub.unknownWord'),
      fix: t('webGithub.unknownFix'),
      setting: null,
      command: null,
      restart: false,
      detail: word || null,
    }
  }
  return {
    title: t(found.title),
    fix: t(found.fix),
    setting: found.setting ?? null,
    command: found.command ?? null,
    restart: found.restart === true,
    detail,
  }
}

/** Why nothing is read, from `reason`. */
export function holdText(reason: string | null | undefined): FixText {
  return fixText(entry(HOLD_WORDS, reason), reason ?? '', null)
}

/**
 * Why changes of the code are held, from `change.reason` or a refused decision. What
 * holds all of GitHub work holds them too.
 */
export function changeHoldText(reason: string | null | undefined): FixText {
  const found = entry(CHANGE_HOLD_WORDS, reason) ?? entry(HOLD_WORDS, reason)
  return fixText(found, reason ?? '', null)
}

/** Why the last read failed, from `lastError`: `word`, `word (HTTP n)` or `internal: Name`. */
export function errorText(lastError: string | null | undefined): FixText {
  const said = (lastError ?? '').trim()
  const word = /^[a-z_]+/.exec(said)?.[0] ?? ''
  return fixText(entry(ERROR_WORDS, word), said, said === word ? null : said)
}

/** Whether an approved change of the ticket is on its way to GitHub: it owes no reply yet. */
export function publishes(ticket: { stage: string; change?: WorkTicket['change'] }): boolean {
  return ticket.stage === 'replying' && ticket.change?.state === 'approved'
}

/** Why the last try to post or to publish failed, while it is still tried; null before one did. */
export function replyTrouble(reason: string | null | undefined): string | null {
  if (!reason) return null
  const said = entry(HOLD_WORDS, reason) ? holdText(reason) : errorText(reason)
  return said.detail && !entry(ERROR_WORDS, /^[a-z_]+/.exec(reason)?.[0])
    ? `${said.title}: ${reason}`
    : said.title
}

export function stageText(stage: string): string {
  const key = entry(STAGE_WORDS, stage)
  return key ? t(key) : t('webGithub.stageUnknown', { word: stage })
}

export interface TicketNote {
  why: string
  /** The next step in a few words, where there is one for the owner. */
  todo: string | null
  next: string
  /** The setting that lets the ticket go on. */
  setting?: string
}

export function ticketWhy(reason: string | null | undefined): TicketNote {
  const found = entry(TICKET_WORDS, reason)
  if (found) return { why: t(found.why), todo: found.do ? t(found.do) : null, next: t(found.next) }
  return {
    why: reason ? t('webGithub.whyUnknown', { word: reason }) : t('webGithub.whyNone'),
    todo: null,
    next: t('webGithub.nextSession'),
  }
}

/**
 * Why a ticket waits for the owner, in one line of a list with other things that wait. A
 * change that is ready comes first, also when an earlier approval of it came to nothing.
 */
export function waitingText(ticket: WorkTicket): string {
  const { stageReason } = ticket
  const { why } = ticketWhy(stageReason)
  if (!hasReadyChange(ticket)) return why
  const ready = t('webGithub.waitingChange')
  return stageReason && stageReason !== 'change_ready' ? `${ready} · ${why}` : ready
}

/** The glyph for it: a change to review waits for the owner also where publishing it failed. */
export function waitingGlyph(ticket: WorkTicket): 'needs_you' | 'failed' {
  if (hasReadyChange(ticket)) return 'needs_you'
  return entry(TICKET_WORDS, ticket.stageReason)?.failed ? 'failed' : 'needs_you'
}

export function decisionText(decision: string): string {
  const key = entry(DECISION_WORDS, decision)
  return key ? t(key) : t('webGithub.decidedUnknown', { word: decision })
}

export function reasonText(reason: string): string {
  const key = entry(REASON_WORDS, reason)
  return key ? t(key) : t('webGithub.whyDecisionUnknown', { word: reason })
}

export function changeStateText(state: string): string {
  const key = entry(CHANGE_STATE_WORDS, state)
  return key ? t(key) : t('webGithub.changeUnknown', { word: state })
}

export function checkText(state: string): string {
  const key = entry(CHECK_WORDS, state)
  return key ? t(key) : t('webGithub.checkUnknown', { word: state })
}

export function flagText(flag: string): string {
  const key = entry(FLAG_WORDS, flag)
  return key ? t(key) : t('webGithub.flagUnknown', { word: flag })
}

/** A ticket's stage as one of the shared state glyphs. */
export function stageGlyph(stage: string): ActivityState {
  switch (stage) {
    case 'running':
    case 'replying':
      return 'working'
    case 'needs_you':
      return 'needs_you'
    case 'answered':
      return 'done'
    default:
      return 'idle'
  }
}
