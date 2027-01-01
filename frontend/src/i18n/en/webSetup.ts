import { defineNamespace } from '../registry'

/** Setup approval cards: an agent's request to change agents, routes or session access. */
export const webSetup = defineNamespace('webSetup', {
  cardTitle: 'Setup request',
  cardLabel: 'Setup request from {agent}: {status}',
  requestedBy: 'Requested by',
  inSession: 'in chat {session}',
  openChat: 'Open the chat',

  // Status
  statusPending: 'Waiting for you',
  statusApproved: 'Applying…',
  statusApplied: 'Applied',
  statusDenied: 'Denied',
  statusExpired: 'Expired',
  statusFailed: 'Failed',
  statusStale: 'Out of date',
  expiresIn: 'Expires in {time}',
  minutes_one: '{count} minute',
  minutes_other: '{count} minutes',
  expiresAt: 'Expires at {time}',
  decidedAt: 'Decided at {time}',

  // The agent's words and the facts
  untrustedLabel: "Agent's words, not verified",
  untrustedHint: 'Check them against the exact changes below. Only those are written.',
  risksTitle: 'Check before approving',
  operationsTitle: 'What it asks for',
  affectedTitle: 'Affects',
  affectedAgents: 'Agents',
  affectedChannels: 'Channels',
  changesTitle: 'Exact changes',
  noChanges: 'No config changes.',
  rawDiff: 'Raw diff (JSON)',
  diffFields_one: '{count} field',
  diffFields_other: '{count} fields',
  diffNew: 'new',
  diffRemoved: 'removed',
  diffChanged: 'changed',
  diffAddedMark: 'Added',
  diffRemovedMark: 'Removed',
  diffBefore: 'Before',
  diffAfter: 'After',
  sectionAgents: 'Agent',
  sectionBindings: 'Chat route',
  sectionSessionAccess: 'Session access',
  sectionOther: 'Setting',
  opAgentCreate: 'Create an agent',
  opTeamCreate: 'Create a team',
  opBindingAdd: 'Route a chat to an agent',
  opBindingRemove: 'Remove a chat route',
  opAgentSet: 'Change an agent',
  opSessionAccessSet: 'Change session access',
  opPersonaSet: "Set an agent's persona",
  opRevert: 'Undo an applied setup change',
  rolesLabel: 'Roles of the new team',
  roleLead: 'Coordinator',
  roleLeadHint: 'May hand work to every other role.',
  roleModel: 'model',
  roleSkills: 'skills',
  roleAvatar: 'avatar',
  rolePersona: 'Persona (SOUL.md)',
  roleInstructions: 'Instructions (AGENTS.md)',
  opUnknown: 'Unknown operation',
  notWritten: 'not in the exact changes',
  notWrittenHint:
    'The agent filed this field, but it is not part of the exact changes below (for example a role only seeds files in the new workspace).',

  // Actions
  approve: 'Approve',
  approving: 'Applying…',
  deny: 'Deny',
  denyConfirm: 'Deny request',
  denyReasonLabel: 'Reason (optional, kept in the record)',
  cancel: 'Cancel',
  edit: 'Edit',
  editHint:
    'Opens the new-agent form with these values. Saving applies it as your own change and denies this request.',
  decisionFailed: "Couldn't decide: {message}",
  errHash: 'This request changed after you opened it. The card was reloaded: review it again.',
  errExpired: 'This request expired.',
  errAlreadyDecided: 'This request was already decided.',
  errOperator: 'This connection cannot decide. Unlock this browser first.',
  errConsole:
    'This request can only be decided in the console: it widens session access, changes the requesting agent itself, or rewrites an existing agent’s persona files.',
  errNoApprovers: 'That channel has no setup approver that takes a code.',
  errApprover: 'Choose which approver the code is for.',
  errCodeLimit: 'Too many codes for this request. Wait for one to expire.',
  errStale: 'The configuration changed since this was requested. Nothing was written.',
  errDoctor: 'Applying it would leave the configuration with errors. Nothing was written.',

  // Results
  resultApplied: 'Applied',
  resultAppliedBody: 'The changes were written.',
  resultRestartTitle: 'Restart required',
  resultRestartBody:
    'The changes take effect after the gateway restarts. Active chats finish first.',
  restartNow: 'Restart now',
  restarting: 'Restarting…',
  restartRequested: 'Restart requested',
  restartFailed: "Couldn't restart: {message}",
  resultDenied: 'Denied',
  resultDeniedReason: 'Reason: {reason}',
  resultFailed: 'Not applied',
  resultFailedBody: 'Nothing was written. {reason}',
  resultExpired: 'Nobody decided in time. Nothing was written.',
  resultStaleTitle: 'Out of date',
  resultStaleBody:
    'The configuration changed after the agent asked, so the request no longer applies. Nothing was written.',
  repropose: 'Ask the agent to propose again',
  reproposing: 'Asking…',
  reproposeSent: 'Asked',
  reproposeMessage:
    'The setup request {id} is out of date because the configuration changed. Please propose it again.',
  reproposeFailed: "Couldn't send: {message}",

  // Proof that this browser is you, the gateway owner
  lockedTitle: 'This browser is locked',
  lockedBody:
    'You can read this setup request, but not decide it until the gateway knows that you are its owner.',
  unlock: 'Unlock',
  unlockTitle: 'Unlock this browser',
  unlockBody:
    'Show the gateway that you are its owner. You do it once: this browser is remembered.',
  unlockLinkStep: 'With a link',
  unlockLinkBody:
    'Run this in your terminal and open the link it prints. It works once and for two minutes.',
  unlockCopy: 'Copy the command',
  unlockCopied: 'Command copied',
  unlockCopyFailed: 'Couldn’t copy the command',
  unlockLinkInvalidTitle: 'That unlock link was already used or has expired',
  unlockLinkInvalidBody: 'Run agentos console --unlock again for a new one.',
  unlockLinkUnusableTitle: 'That unlock link can’t be used here',
  unlockLinkUnusableBody:
    'This console is connected to a remote gateway, and an unlock link only works for the gateway that serves the page. Open the link on the gateway’s own machine, or paste the owner secret.',
  unlockField: 'Owner secret',
  unlockWhere: 'Or paste it here. It is in this file of the AgentOS state folder:',
  unlockFile: 'wallets/operator.secret',
  unlockSubmit: 'Unlock',
  unlockRejectedTitle: 'That secret was not accepted',
  unlockRejectedBody:
    'The secret changes every time the gateway restarts. Copy the current one, or run agentos console --unlock again.',
  unlockBusyTitle: 'An agent command is running',
  unlockBusyBody:
    'While an agent runs a command the gateway will not trust this browser as you, the gateway owner. Try again when it finishes.',
  unlockRetry: 'Try again',
  forget: 'Forget',
  forgetting: 'Forgetting…',
  forgetFailed: "Couldn't forget it: {message}",
  rememberedHeading: 'Remembered browsers',
  rememberedHint:
    'Browsers you unlocked once stay unlocked until {days} days after their last use. Forget one to lock it; agentos console --lock-all forgets every one.',
  rememberedNone: 'No browser is remembered.',
  rememberedThis: 'This browser',
  rememberedLastUsed: 'Last used {time}',
  rememberedExpires: 'Remembered until {date}',
  rememberedUnavailable: 'Unlock this browser to see and forget the remembered browsers.',
  rememberedLoadFailed: "Couldn't load the remembered browsers: {message}",
  editLocked: 'Unlock to edit',
  editLockedAgents:
    'Unlock this browser to edit agents: it has not proved that you are the gateway owner.',

  // Settings: [setup]
  autoApplyTitle: 'Setup requests from chat',
  autoApplyLabel:
    'When you ask an agent in chat to set something up, which changes apply without asking first.',
  autoApplyOperator: 'My own requests',
  autoApplyOperatorDesc:
    'In your own chat, with full access, the change applies at once and you can undo it. Changes to an agent’s access or persona, or that widen session access, still wait for one click.',
  autoApplyAll: 'Everything I ask for',
  autoApplyAllDesc:
    'Access and persona changes apply at once too, when you ask from this console, the desktop app or the terminal. Never from a chat with the bot.',
  autoApplyNever: 'Always ask',
  autoApplyNeverDesc: 'Every change waits for your approval.',
  rememberDaysLabel: 'Remember an unlocked browser for (days)',
  rememberDaysHelp:
    'How long a browser you unlocked stays unlocked after its last use (1 to 90). Using it again starts the clock over, but a browser is locked again 90 days after you unlocked it, however often it is used.',

  // Applied at once (the gateway owner's own request)
  appliedTitle: 'Applied',
  appliedCardLabel: 'Setup applied at once: {status}',
  appliedFrom: 'You asked {agent} in {where}; it applied this at once.',
  whereConsole: 'this console',
  whereDesktop: 'the desktop app',
  whereCli: 'the terminal',
  whereChannel: 'a chat with the bot',
  appliedChanges: 'What changed',
  appliedUndoHint: 'Undo puts the previous settings back, as long as nothing else changed them.',
  undo: 'Undo',
  undoing: 'Undoing…',
  undoLocked: 'Unlock this browser to undo',
  undoneTitle: 'Undone',
  undoneBody: 'The previous settings are back.',
  undoneByRequest: 'Undid {id}.',
  undoKept: 'Workspace folders stay on disk: {paths}',
  undoFailed: "Couldn't undo: {message}",
  undoConflictTitle: 'This can’t be undone',
  undoConflictBody:
    'The configuration changed since, and undoing would overwrite that. Change it back by hand or ask the agent for the setup you want now.',
  undoNotRevertable: 'Only an applied change that was not already undone can be undone.',
  appliedAskedTo: 'Ask the agent to undo it, or press Undo.',

  // Chat channels
  consoleOnlyTitle: 'Approve here: chat channels can’t approve this',
  consoleOnlyBody:
    'It widens session access, changes the requesting agent itself, or rewrites an existing agent’s persona files, so a chat button or code is refused.',
  decidedByChannel: 'Approved by {sender} on {channel}',
  deniedByChannel: 'Denied by {sender} on {channel}',
  decidedByChannelCode: 'Approved by {sender} on {channel} with a one-time code',
  codeTitle: 'Approve from email',
  codeBody:
    'Get a one-time code, then send /approve-setup {id} <code> from the approver’s address. It works once, for one approver.',
  codeChannel: 'Channel',
  codeApprover: 'Approver',
  codeGet: 'Get a code',
  codeGetting: 'Getting…',
  codeShownOnce: 'Shown once. Close this and it is gone.',
  codeExpires: 'Valid for {time} for {approver} on {channel}, {attempts} tries.',
  codeCopy: 'Copy the command',
  codeCopied: 'Copied',
  codeDone: 'Done',
  codeFailed: "Couldn't get a code: {message}",

  // Lists
  inboxKind: 'Setup request',
  inboxRowTitle: 'Asked by {agent}',
  inboxTitle: 'Setup requests',
  inboxHint: 'Agents asking to change agents, routes or session access',
  dockLabel: 'Setup requests in this chat',

  // Edit form banner
  editBannerTitle: 'Prefilled from setup request {id}',
  editBannerBody: 'Saving applies it as your own change and denies the request.',
  editBannerMissing: 'This form has no input for: {fields}. They are not carried over.',
  editDenyReason: 'Edited and applied by the gateway owner',
  editDenyFailed:
    'The agent was saved, but request {id} could not be closed: {message}. Deny it from its card.',
} as const)
