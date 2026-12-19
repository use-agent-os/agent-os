import { defineNamespace } from '../registry'

/** Settings › Learning copy: habits learned from the owner's own conversations. */
export const webSetLearning = defineNamespace('webSetLearning', {
  dash: '–',
  refresh: 'Refresh',
  cancel: 'Cancel',
  save: 'Save',
  saving: 'Saving…',

  // Load states.
  loading: 'Loading what was learned',
  loadFailed: "Couldn't load what was learned",
  unsupportedTitle: 'This gateway does not support learning yet',
  unsupportedBody: 'Update the gateway to review what AgentOS learns from your conversations.',
  ownerOnlyTitle: 'Owner only',
  ownerOnlyBody:
    "Only the owner's console can see or change what AgentOS learns, and the gateway does not count this connection as one.",

  // Status card.
  statusTitle: 'Learning from your conversations',
  statusHelp:
    'AgentOS notes habits that repeat across your own private conversations and suggests them here. Nothing reaches an agent until you accept it.',
  toggleLabel: 'Learn from my conversations',
  stateOn: 'On',
  stateOff: 'Off',
  offTitle: 'Learning is off',
  offBody:
    'Turn it on to get suggestions from habits you repeat: a reply language, a level of detail, the same steps in the same order.',
  activeSince: 'Learning since {date}',
  rules: 'How it works',
  rule1:
    'A habit is suggested only after it shows up in {threshold} separate conversations with you.',
  rule2: 'Only counts and short labels are kept, never what you wrote.',
  rule3: "Each agent learns on its own; one agent never sees another agent's suggestions.",
  rule4:
    "Accepting adds one line to that agent's context on your own turns. It never changes permissions, installs anything or runs anything.",
  tilePending: 'Waiting for review',
  tileAccepted: 'In use',
  tileAgents: 'Agents',
  clear: 'Clear everything',
  clearTitle: 'Clear everything learned?',
  clearBody:
    'Every suggestion, every accepted preference and the list of dismissed patterns is deleted. Agents stop using accepted preferences. This cannot be undone.',
  enableTitle: 'Turn on learning?',
  enableBody:
    'AgentOS will count habits that repeat across your own private conversations. It never stores what you wrote, never calls a model or the network to learn, and adds nothing to an agent until you accept it here.',
  enableConfirm: 'Turn on learning',
  // Turning off keeps accepted preferences, inert; turning on revives them.
  enableKept_one: '{count} preference you accepted earlier applies again',
  enableKept_other: '{count} preferences you accepted earlier apply again',
  enableKeptBody:
    'They reach their agents again as soon as learning is on. Revoke any you no longer want under In use.',
  disableTitle: 'Turn off learning?',
  disableBody:
    'All suggestions waiting for review are deleted, along with the progress toward new ones; if you turn learning back on, counting starts over. Accepted preferences are kept, but agents stop using them until learning is on again. This cannot be undone.',
  disableConfirm: 'Turn off and delete suggestions',

  // Lists.
  agentFilter: 'Agent',
  allAgents: 'All agents',
  pendingTitle: 'Waiting for your review',
  pendingHelp: 'Suggestions stay here until you accept, edit or dismiss them.',
  acceptedTitle: 'In use',
  acceptedHelp: "Accepted preferences, added to the agent's context on your own turns.",
  emptyTitle: 'Nothing learned yet',
  emptyBody:
    'A suggestion appears after the same habit shows up in {threshold} separate conversations.',
  emptyPending: 'No suggestions are waiting.',
  emptyAccepted: 'Nothing accepted yet.',
  emptyFiltered: 'Nothing for this agent.',
  suppressedTitle_one: 'Not suggested again ({count})',
  suppressedTitle_other: 'Not suggested again ({count})',
  suppressedHelp:
    'Patterns you dismissed or revoked. They are not suggested again unless you clear everything.',

  // Item card.
  kindPreference: 'Preference',
  kindBehavior: 'Habit',
  kindWorkflow: 'Workflow draft',
  kindCorrection: 'Correction',
  statusPending: 'Waiting',
  statusAccepted: 'In use',
  agent: 'Agent',
  evidence_one: 'Seen in {count} separate conversation',
  evidence_other: 'Seen in {count} separate conversations',
  evidenceLabel: 'Evidence',
  suggestedLabel: 'Suggested',
  decidedLabel: 'Accepted',
  replaces: 'Replaces: {text}',
  replacesUnknown: 'Replaces a preference that is no longer in use',
  steps: 'Steps, in order',
  draft: 'Skill draft',
  draftNote:
    'A draft to read or export. It is not installed and never runs; install it yourself if you want it.',
  exportMarkdown: 'Export markdown',
  exported: 'Exported {name}',
  review: 'Review',
  edit: 'Edit',
  dismiss: 'Dismiss',
  revoke: 'Revoke',

  // Review.
  reviewTitle: 'Review before accepting',
  reviewReplaceTitle: 'Review before replacing',
  reviewBody: 'This exact text is added to the context of {agent} on your own turns:',
  reviewReplaceBody:
    'Accepting replaces the preference {agent} uses now. The old one stops reaching the agent.',
  reviewBefore: 'In use now',
  reviewAfter: 'Replaced with',
  reviewWorkflow: 'The draft itself stays a draft: accepting does not install or run it.',
  accept: 'Accept',
  replace: 'Replace',

  // Edit.
  editTitle: 'Edit suggestion',
  editBody:
    'Choose the variant that fits. The suggestion keeps waiting for your review after you save.',
  editVariants: 'Variants',

  // Dismiss / revoke.
  dismissTitle: 'Dismiss this suggestion?',
  dismissBody: 'It is removed and the same pattern is not suggested again.',
  revokeTitle: 'Revoke this preference?',
  revokeBody: 'The agent stops using it, and the same pattern is not suggested again.',
  revokeCorrectionBody:
    'The agent stops using it, and the same pattern is not suggested again. The correction waiting to replace it is removed too.',

  // Results.
  doneEnable: 'Learning is on',
  doneDisable: 'Learning is off. Suggestions waiting for review were deleted.',
  doneClear: 'Everything learned was cleared',
  doneAccept: 'Accepted',
  doneDismiss: 'Dismissed',
  doneRevoke: 'Revoked',
  doneEdit: 'Saved',
  failed: "Couldn't save that change: {message}",
  retry: 'Try again',
  stale:
    'What was learned changed since you opened it, so nothing was saved. The list is up to date now: review it again.',
  ownerOnlyAction: "Only the owner's console can change what AgentOS learns.",
} as const)
