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
  opUnknown: 'Unknown operation',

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
  errOperator: 'This connection cannot decide. Unlock approvals first.',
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

  // Operator proof
  lockedTitle: 'Approvals are locked in this browser',
  lockedBody:
    'You can read the request, but only the operator can decide it. Unlock approvals with the operator secret.',
  unlock: 'Unlock approvals',
  unlockTitle: 'Unlock approvals',
  unlockBody:
    'Paste the gateway’s operator secret. It stays in this tab (session storage), is sent only over the WebSocket, and is never saved to disk by the console.',
  unlockWhere:
    'Find it in the file wallets/operator.secret in the AgentOS state folder, or run agentos console --unlock to open an unlocked link.',
  unlockField: 'Operator secret',
  unlockSubmit: 'Unlock',
  unlockWorking: 'Unlocking…',
  unlockRejectedTitle: 'That secret was not accepted',
  unlockRejectedBody:
    'The secret changes every time the gateway restarts. Copy the current one, or run agentos console --unlock again.',
  unlockBusyTitle: 'An agent command is running',
  unlockBusyBody:
    'While an agent runs a command the gateway will not trust this browser as the operator. Try again when it finishes.',
  unlockRetry: 'Try again',
  unlockedTitle: 'Approvals are unlocked',
  lock: 'Lock again',
  editLocked: 'Unlock to edit',
  editLockedAgents:
    'Unlock approvals to edit agents: this browser has not proved it is the operator.',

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
  editDenyReason: 'Edited and applied by the operator',
} as const)
