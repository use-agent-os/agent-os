import { defineNamespace } from '../registry'

/** Copy of the Task Manager page (web/features/tasks), fed by `tasks.active`. */
export const webTasks = defineNamespace('webTasks', {
  title: 'Task Manager',
  subtitle: 'What your agents are running right now, and what just ended',
  showSystem: 'System runs',
  showSystemHint: 'Heartbeats and memory reviews the gateway starts on its own',

  // "Running now" summary
  runningNow: 'Running now',
  runningCount: '{count} running',
  queuedCount: '{count} waiting',
  runningTokens: 'Tokens',
  runningCost: 'Cost',
  runningUsageHint: 'Totals of the sessions with work running; they move when a turn ends',

  // Sections
  liveSection: 'Running and waiting',
  recentSection: 'Recently finished',
  recentEmpty: 'Nothing has finished yet.',
  listLabel: '{section}: {count}',

  // Kinds
  kindMain: 'Chat',
  kindChannel: 'Channel',
  kindSubagent: 'Subagent',
  kindAcp: 'Coding agent',
  kindCron: 'Scheduled',
  kindHeartbeat: 'Heartbeat',
  kindMemory: 'Memory review',

  // Statuses
  statusQueued: 'Waiting',
  statusRunning: 'Running',
  statusSucceeded: 'Done',
  statusFailed: 'Failed',
  statusCancelled: 'Stopped',
  statusTimeout: 'Timed out',
  statusAbandoned: 'Interrupted',
  statusOther: 'Ended',

  // What a task is doing
  stepTool: 'Using {tool}',
  stepUsing: 'Using',
  stepToolFor: 'for {duration}',
  stepTools: 'In a tool',
  stepWorking: 'Working',
  stepWaiting: 'Waiting for its turn',
  acpRead: 'Reading a file',
  acpEdit: 'Editing a file',
  acpDelete: 'Deleting a file',
  acpMove: 'Moving a file',
  acpSearch: 'Searching',
  acpExecute: 'Running a command',
  acpThink: 'Thinking',
  acpFetch: 'Fetching',
  acpText: 'Writing its answer',
  acpOther: 'Working',
  acpToolCalls_one: '{count} step',
  acpToolCalls_other: '{count} steps',

  // Row facts
  agent: 'Agent {agent}',
  startedAt: 'Started {time}',
  queuedAt: 'Queued {time}',
  elapsed: 'Elapsed',
  ranFor: 'Ran {duration}',
  neverStarted: 'Never started',
  from: 'From {parent}',
  usage: '{tokens} tokens · {cost}',
  usageHint: 'The session’s totals',

  // Actions
  open: 'Open',
  openTitle: 'Open {title}',
  openParent: 'Open the session that started it',
  stop: 'Stop',
  stopTitle: 'Stop {title}, {kind}, {status}',
  stopConfirmTitle: 'Stop this run?',
  stopConfirmBody:
    'This stops the run in {title}. Every running subagent and coding agent under this session stops too.',
  stopConfirmQueued:
    'This removes the waiting message from {title}. Nothing that is already running stops.',
  stopConfirmAcp: 'This stops the coding agent’s turn in {title} and drops its waiting messages.',
  stopConfirm: 'Stop run',
  stopping: 'Stopping…',
  stopped: 'Stopped',
  alreadyEnded: 'It had already ended',
  stopFailed: 'Could not stop it: {message}',

  // States
  loading: 'Loading tasks',
  emptyTitle: 'Nothing is running',
  emptyBody: 'Turns, subagents, coding agents and scheduled runs show up here while they work.',
  errorTitle: 'Could not load tasks',
  errAgentWindow:
    'An agent’s shell was running when this page connected, so the gateway gives this connection an agent’s rules and does not list other sessions’ work. Reload the page once the shell has finished.',
  errAgent: 'This connection belongs to an agent, which cannot list other sessions’ work.',
  unsupportedTitle: 'This gateway does not list tasks',
  unsupportedBody: 'Update AgentOS to see running work here.',
} as const)
