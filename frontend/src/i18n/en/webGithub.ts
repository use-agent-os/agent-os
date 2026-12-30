import { defineNamespace } from '../registry'

// The GitHub page (web/features/github): `work.status`, `work.tickets`,
// `work.events` and `work.stop`. Every word the gateway answers with has its
// text here; `words.ts` maps one to the other.
export const webGithub = defineNamespace('webGithub', {
  title: 'GitHub',
  subtitle: 'Mentions in issues and pull requests, answered in the thread.',
  needCount_one: '{count} needs you',
  needCount_other: '{count} need you',
  needCountMore: 'More than {count} need you',

  // The source line
  sourceLabel: 'GitHub source',
  reading: 'Reading',
  readingFirst: 'Starting to read',
  readingWaits: 'Waiting to read',
  readingLast: 'Last known:',
  asAccount: 'as @{login}',
  byAgent: 'agent {agent}',
  modeObserve: 'mode observe',
  modeObserveHint:
    'A comment by an allowed person that does not mention the agent is listed as “would accept”. Nothing runs for it.',
  modeOff: 'mode off',
  modeOffHint:
    'A comment that does not mention the agent is listed only in a thread with an open ticket.',
  lastRead: 'read {when}',
  neverRead: 'not read yet',
  nextRead: 'next {when}',
  nextTry: 'next try {when}',
  firstReadHint:
    'Nothing has been read since the gateway started. [work] is read once at start: if this stays, restart the gateway.',

  agoNow: 'just now',
  agoSeconds: '{count}s ago',
  agoMinutes: '{count}m ago',
  agoHours: '{count}h ago',
  agoDays: '{count}d ago',
  inNow: 'now',
  inSeconds: 'in {count}s',
  inMinutes: 'in {count}m',
  inHours: 'in {count}h',

  // The source, when it is held back or failing
  blockedTitle: 'GitHub is not being read',
  blockedEffect: 'Nothing is read, run or posted until this is fixed.',
  restartEffect: 'Nothing is read, run or posted until it restarts.',
  failingTitle: 'The last read of GitHub failed',
  failures_one: '{count} failed read',
  failures_other: '{count} failed reads in a row',
  settingLabel: 'Setting',
  commandLabel: 'Command',
  applyRestart: 'After changing this setting, approve the edit and restart the gateway:',
  applyOnly: 'After changing this setting, approve the edit:',
  detailLabel: 'Detail',
  unknownWord: 'The gateway gave a reason this version does not know',
  unknownFix: 'Update to a newer version, or look the word up in the gateway log.',
  sourceError: 'Could not read the state of GitHub work',

  holdDisabled: 'GitHub work is turned off',
  holdDisabledFix: 'Set it to true.',
  holdAgentMissing: 'No agent is named to answer',
  holdAgentMissingFix: 'Name an agent of its own.',
  holdAgentIsMain: 'The main agent cannot answer on GitHub',
  holdAgentIsMainFix:
    'What the agent can read can end up in a public reply. Name an agent used only for this.',
  holdAgentIsTrading: 'The trading agent cannot answer on GitHub',
  holdAgentIsTradingFix:
    'Its prompt names your wallets and limits. Name an agent used only for this.',
  holdAgentUnknown: 'The named agent does not exist or is turned off',
  holdAgentUnknownFix:
    'Add it with agentos agents add, turn it on, or name another agent in the setting.',
  holdWorkspaceNotStrict: 'Agents may leave their workspace folder',
  holdWorkspaceNotStrictFix:
    'A ticket turn must stay inside its own folder. Remove workspace_strict = false.',
  holdWorkspaceNotDedicated: 'The agent’s workspace holds something that is not its own',
  holdWorkspaceNotDedicatedFix:
    'It is or contains another agent’s workspace, the gateway’s state, the gh login or your home folder. Give the agent a folder of its own.',
  holdToolsReduced: 'Your tool policy takes a tool away that the agent needs',
  holdToolsReducedFix:
    'A ticket turn uses list_dir and read_file. Allow both for this agent. The minimal, messaging and memory_only profiles do not.',
  holdProviderHasOwnTools:
    'A model that sees the ticket runs in a command line client with tools of its own',
  holdProviderHasOwnToolsFix:
    'The Codex CLI always keeps some, Claude Code does with extra_args. Choose another provider for this agent, for every router tier and for the side tasks in [auxiliary].',
  holdAgentHasSkills: 'The agent has skills',
  holdAgentHasSkillsFix:
    'The list of skills would be part of its prompt. Set skills = [] on this agent.',
  holdExternalMemory: 'A memory provider from outside is set',
  holdExternalMemoryFix:
    'What it recalls would be part of the agent’s prompt. Remove [memory.provider], then restart the gateway.',
  holdRepoMissing: 'No repository is named',
  holdRepoMissingFix: 'Set it to owner/name.',
  holdGhConfigDirMissing: 'The folder with the agent’s GitHub login is not named',
  holdGhConfigDirMissingFix: 'Point it at the folder gh was signed in to.',
  holdGhConfigDirNotFound: 'The folder with the agent’s GitHub login does not exist',
  holdGhConfigDirNotFoundFix: 'Sign gh in to that folder, or name another folder in the setting.',
  holdGhConfigDirNotProtected: 'Agents’ tools could read the GitHub login where it is',
  holdGhConfigDirNotProtectedFix:
    'Sign gh in to a folder under ~/.config/gh/, which agents’ tools are kept out of, and name that folder.',
  holdAccountIdMissing: 'The agent’s GitHub account is not named',
  holdAccountIdMissingFix: 'Set it to the account’s numeric id.',
  holdNobodyAllowed: 'Nobody is allowed to ask',
  holdNobodyAllowedFix: 'List the people who may ask.',
  holdOwnAccountAllowed: 'The agent’s own account is on the list of people who may ask',
  holdOwnAccountAllowedFix: 'Take it off the list.',
  holdGhNotFound: 'The GitHub CLI is not installed where the gateway looks',
  holdGhNotFoundFix: 'Install gh on the gateway’s machine, on the PATH the gateway runs with.',
  holdCheckFailed: 'The setup could not be checked',
  holdCheckFailedFix: 'The gateway log has the error, under work.check_failed.',
  holdStartFailed: 'GitHub work could not start',
  holdStartFailedFix:
    'The gateway log has the error, under work.start_failed. Restart the gateway once it is fixed.',
  holdRestartNeeded: 'The gateway has to be restarted',
  holdRestartNeededFix:
    'Settings that GitHub work uses were changed after the gateway started. Restart it to use them. If it runs in a terminal, stop it there and start it again.',
  holdSafeMode: 'The gateway is in safe mode',
  holdSafeModeFix:
    'It stopped uncleanly several times in a few minutes and holds automatic work back. Safe mode ends by itself once it stays up.',
  openHealth: 'Open Health',

  errAccountMismatch: 'gh is signed in as a different account than the config names',
  errAccountMismatchFix:
    'Sign the agent’s account in to the folder work.github.gh_config_dir names, or correct the id if it is wrong.',
  errNotSignedIn: 'gh is not signed in',
  errNotSignedInFix: 'Run gh auth login with GH_CONFIG_DIR set to the folder this setting names.',
  errRateLimited: 'GitHub asked for a pause',
  errRateLimitedFix: 'It passes by itself. If it keeps coming back, read less often.',
  errForbidden: 'GitHub refused access',
  errForbiddenFix: 'Check that the agent’s account may read this repository.',
  errNotFound: 'GitHub shows the agent’s account no such repository',
  errNotFoundFix: 'Check the name, and that the account can see it if it is private.',
  errRejected: 'GitHub rejected the request',
  errRejectedFix: 'Check the repository name and the account’s access.',
  errRepositoryMoved: 'The repository has a new name',
  errRepositoryMovedFix: 'Put the new name in the setting.',
  errUnreachable: 'GitHub cannot be reached',
  errUnreachableFix: 'Check the network of the gateway’s machine.',
  errTimedOut: 'GitHub took too long to answer',
  errTimedOutFix: 'Check the network of the gateway’s machine if it keeps happening.',
  errGhNotRunnable: 'The gh program could not be started',
  errGhNotRunnableFix: 'Check that gh runs on the gateway’s machine, as the gateway’s user.',
  errAnswerTooLarge: 'GitHub’s answer was too large to read',
  errAnswerTooLargeFix: 'If it keeps happening, report it with the gateway log.',
  errUnexpectedAnswer: 'GitHub’s answer could not be understood',
  errUnexpectedAnswerFix: 'If it keeps happening, update gh, or report it with the gateway log.',
  errThreadLocked: 'GitHub says the thread is locked',
  errThreadLockedFix: 'Unlock the thread on GitHub.',
  errThreadMoved: 'The thread is in another repository now',
  errThreadMovedFix: 'Nothing is posted there.',
  errThreadTooLong: 'The thread is too long to look for an earlier reply',
  errThreadTooLongFix: 'Nothing is posted, so an answer is not posted twice.',
  errPushFailed: 'The commit could not be pushed to GitHub',
  errPushFailedFix:
    'Check the network of the gateway’s machine, and that the agent’s account may push to its fork.',
  errPublish: 'The gateway ran into an error of its own',
  errPublishFix: 'The gateway log has the kind of error, under turn_outbox.delivery_failed.',
  errInternal: 'Reading failed inside the gateway',
  errInternalFix: 'The gateway log has the error, under work.poll_failed.',

  // Why nobody can ask for a change of the code
  changeDisabled: 'Changing code on request is turned off',
  changeDisabledFix: 'Set it to true.',
  changeNotAvailable: 'The gateway’s release cannot change code yet',
  changeNotAvailableFix:
    'Update the gateway. Until then the setting has no effect, and questions are answered as before.',
  changeNobodyAllowed: 'Nobody is allowed to ask for a change',
  changeNobodyAllowedFix: 'List the people who may ask for one.',
  changeUserCannotAsk: 'Somebody on the list for changes may not ask questions',
  changeUserCannotAskFix: 'Everybody on it has to be in work.github.allowed_users too.',
  changeCheckMissing: 'No check is set up for a change',
  changeCheckMissingFix: 'Set it to the command that checks the repository, as a list.',
  changeCheckPath: 'A folder that the check should read is missing or not allowed',
  changeCheckPathFix:
    'Make it, correct its path or take it out. Not allowed are protected folders, and any that is or holds your home folder or the gateway’s state.',
  changeToolsReduced: 'Your tool policy takes a tool away that writing a change needs',
  changeToolsReducedFix:
    'Allow read_file, list_dir, write_file, edit_file and apply_patch for this agent.',
  changeGitNotFound: 'Git is not installed where the gateway looks',
  changeGitNotFoundFix: 'Install git on the gateway’s machine, on the PATH the gateway runs with.',
  changeRepository: 'The config names another repository than the one of this ticket',
  changeRepositoryFix:
    'Nothing more is written or published for this ticket until the setting names its repository again. A change that is ready can still be discarded, and the ticket stopped.',
  changeCannotConfine: 'This machine cannot close the check off from the rest of it',
  changeCannotConfineFix:
    'It needs Linux with bubblewrap (bwrap) installed and allowed to run, and a gateway in your own user session with systemd: not in a container, and not as a system service. The gateway log says what is in the way, under work.changes_held, and the guide has a command to try. Questions are answered all the same.',

  // Off
  offTitle: 'Let people ask an agent on GitHub',
  offBody:
    'Someone you allow mentions the agent’s account in an issue or pull request, and it answers there, once. It reads files and changes nothing. It is off until you set it up.',
  offSaveNote:
    'This page cannot save it. You edit the config file on the gateway’s machine, approve it and restart.',
  offPublic:
    'What the agent can read can end up in a public reply, the clone’s .git folder included. Use an agent only for this, and keep nothing private in its workspace.',
  offStep1: 'Sign in a GitHub account for the agent',
  offStep1Body:
    'Not your own. Install the GitHub CLI and give the login a folder of its own under ~/.config/gh/. The two gh api lines print the ids for step 3.',
  offStep2: 'Give it an agent of its own, without skills',
  offStep2Body:
    'Then clone the repository inside that agent’s workspace folder, not in place of it.',
  offStep3: 'Fill in the gateway’s config file',
  offStep3Body:
    'It is ~/.agentos/config.toml unless you moved it. Step 2 has written both tables with their defaults: put this in their place, as a second [work] is an error. Use your own names and ids.',
  offStep4: 'Approve the edit and restart',
  offStep4Body: '[work] is an owner-only setting, so the gateway waits for your approval.',
  offGuide: 'Read the full guide',
  offConfigLabel: 'Example config',
  copy: 'Copy',
  copied: 'Copied',
  copyFailed: 'Could not copy. Select the text instead.',

  // Needs you
  needsTitle: 'Needs you',
  heldWaits_one: '{count} requested change waits for your setup',
  heldWaits_other: '{count} requested changes wait for your setup',
  needsClear: 'Nothing needs you',
  needsClearHint: 'No ticket is waiting for you.',
  needsNoTicket: 'No ticket needs you',
  needsNotReadHint: 'What was asked since the last read is not here yet.',
  needsStale: 'As of the last connection',
  needsStaleClear: 'No ticket needed you when the connection was lost',
  needsLoading: 'Checking what needs you…',
  needsError: 'Could not check what needs you',

  // Tickets
  ticketsTitle: 'Tickets',
  ticketsLoading: 'Loading tickets…',
  ticketsError: 'Could not load the tickets',
  ticketsEmpty: 'No tickets yet',
  ticketsEmptyBody: 'When an allowed person mentions the agent, the thread shows up here.',
  ticketsEmptyMention: 'When an allowed person mentions @{login}, the thread shows up here.',
  ticketsNoOthers: 'No other tickets.',
  ticketNotShown:
    'The opened ticket is not in the lists shown. It may be under another filter, or among older ones.',
  showLabel: 'Show tickets',
  showAll: 'All others',
  groupWorking: 'Working',
  groupAnswered: 'Answered',
  groupStopped: 'Stopped',
  noneWorking: 'No run is waiting or going',
  noneAnswered: 'No answered tickets',
  noneStopped: 'No stopped tickets',
  countMore: '{count}+',
  countMoreLabel: 'more than {count}',
  older: 'Show older',
  olderIn: 'Show older: {group}',
  loadingOlder: 'Loading…',

  stageQueued: 'Waiting for a run',
  stageRunning: 'The agent is working',
  stageReplying: 'Posting the reply',
  stageReplyWaits: 'The reply is saved and waits',
  stagePublishing: 'Publishing the change',
  stagePublishWaits: 'The approved change waits',
  stageAnswered: 'Answered',
  stageNeedsYou: 'Needs you',
  stageStopped: 'Stopped',
  stageUnknown: 'In a stage this version does not know: {word}',

  askedBy: 'asked by {login}',
  askedBySomeone: 'asked by an unnamed account',
  untitled: '(no title)',
  linkThread: 'Thread',
  linkReply: 'Reply',
  linkSession: 'Latest run',
  linkThreadLabel: 'Thread {thread} on GitHub',
  linkReplyLabel: 'Reply in {thread} on GitHub',
  linkSessionLabel: 'Latest run for {thread}, its session',
  sessionNote:
    'Open the latest run to read it, but do not go on working in it: what people wrote on GitHub is in its history, and your own turn may use every tool you have.',
  linkCommentLabel: '{who}: open the comment on GitHub',

  // Why a ticket needs you
  whyTimedOut: 'The run was not done within its time limit and was cancelled',
  whyRunFailed: 'The run failed',
  whyNoAnswer: 'The run ended without an answer',
  whyInterrupted: 'Its run was cut off three times, so it was not started again',
  whyReplyNotSent: 'The reply could not be posted for 7 days',
  whyReplyThreadLocked: 'GitHub refused the reply: the thread is locked',
  whyReplyNotFound: 'GitHub refused the reply: the thread is gone or out of the account’s reach',
  whyReplyRejected: 'GitHub refused the reply',
  whyRepositoryChanged: 'The config names another repository now',
  whyAskerNotAllowed: 'Whoever asked is not on the list of people who may ask any more',
  whyReplyThreadMoved: 'GitHub refused the reply: the thread is in another repository now',
  whyPostedAsOther: 'The reply was posted by another GitHub account',
  whyAgentChanged: 'The config names another agent now, so the gateway ended the ticket',
  whyChangeReady: 'A change is ready for you to look at',
  whyChangerNotAllowed:
    'Whoever asked for the change is not on the list of people who may ask for one any more',
  whyNoChange: 'The run changed nothing',
  whyChangeTooLarge: 'The change is larger than your limit',
  whyChangeNotReviewable:
    'The change has a part that cannot be shown to you, such as a link or a binary file',
  whyRepositoryTooLarge: 'The repository is too large for the agent to change',
  whyFetchFailed: 'The repository could not be fetched',
  whyBranchMoved: 'Publishing failed: somebody else changed its branch',
  whyPullClosed: 'The ticket’s pull request is closed or merged, so no change can go into it',
  whyPullUnusable: 'No change can go into the ticket’s pull request any more',
  whyForkRefused: 'Publishing failed: GitHub refused the agent’s account a fork',
  whyPublishRefused: 'Publishing failed: GitHub refused it',
  whyWorkflowRefused: 'Publishing failed: the agent’s GitHub login lacks the scope workflow',
  whyLoginUnusable: 'Publishing failed: the gateway cannot use the name of the agent’s account',
  whyPublicUnknown: 'GitHub did not say what of this ticket is public already',
  whyPublishNotDone: 'Publishing failed: it was not done within 7 days',
  whyChangeDiscarded: 'You discarded the change',
  whyChangeHeld: 'Changes are held, so its run waits',
  whyHeld: 'Held: {why}',
  lastTry: 'The last try failed: {why}. It is tried again',
  whyUnknown: 'It stopped for a reason this version does not know: {word}',
  whyNone: 'The gateway gave no reason',
  doAsk: 'Ask again in the thread to start another run.',
  doAskAllowed: 'Somebody on the list has to ask again.',
  doUnlockThread: 'Unlock the thread on GitHub, then ask again.',
  doStopGone: 'If the thread is gone, stop the ticket.',
  doStopMoved: 'Stop the ticket: the other repository is not read.',
  doPullClosed: 'Open it again, or stop the ticket and ask again.',
  doNotRead: 'Its repository is not read now.',
  doLookReply: 'Look at the reply, and delete it if it should not stand.',
  nextAsk:
    'No reply was posted for this run. A new mention by an allowed person in the thread starts another one.',
  nextSession:
    'No reply was posted for this run. Its session shows how far it got. A new mention by an allowed person in the thread starts another one.',
  nextLocked:
    'No reply was posted for this run. Unlock the thread on GitHub first. A new mention there by an allowed person then starts another one.',
  nextRepository:
    'It goes on by itself once this setting names its repository again. Stop the ticket if it should not.',
  nextRepositoryReply:
    'The saved answer is posted once this setting names its repository again, within 7 days. Stop the ticket if it should not be.',
  nextNotRead:
    'The config names another repository now. A new mention in the thread starts a run only once this setting names its repository again. Stop the ticket if nothing is left to do.',
  nextInterrupted:
    'The gateway crashed, the setup changed, or a message got into the run’s session. No reply was posted. A new mention by an allowed person in the thread starts another run.',
  nextAskerNotAllowed:
    'No run was started for it. A new mention by somebody who is on the list starts one.',
  nextMoved:
    'No reply was posted for this run, and the other repository is not read. Stop the ticket if nothing is left to do.',
  nextPostedAsOther:
    'gh was signed in as somebody else at that moment. Look at the reply and delete it if it should not stand, then check the login in work.github.gh_config_dir.',
  nextAgentChanged:
    'A new mention by an allowed person in the thread opens a new ticket for that agent.',
  nextReplying: 'The answer is saved. Posting it is tried for up to 7 days.',
  nextPublishing:
    'It is tried for up to 7 days after your approval. Then the change waits for your decision again.',
  nextRepositoryPublish:
    'The approved change is published once this setting names its repository again. If that takes more than 7 days from your approval, you decide again. Stop the ticket if it should not be published.',
  nextChangeReady: 'It is published only after you approve it.',
  nextChangerNotAllowed:
    'No run was started for it. A new request by somebody who is on that list starts one.',
  nextChangeFailed:
    'The run left no change to look at. A new request by an allowed person in the thread starts another one.',
  // Only the reason is known where these two stand, not whether a commit was pushed
  // (`publicText`): so they say what holds in both cases.
  nextNotPublished:
    'Your approval of the change is void: decide again. If its commit was pushed already, it stays public in the agent’s fork.',
  nextPullClosed:
    'Approving a version does not help while it is closed. If it was only closed, open it again on GitHub, then approve the change or ask for it again. If it was merged, stop the ticket and ask again in the thread: that opens a new ticket with a pull request of its own. If its commit was pushed already, it stays public in the agent’s fork.',
  nextPullUnusable:
    'It belongs to another account than the config names, or its fork was deleted, so no run was started. Stop the ticket and ask again in the thread: that opens a new ticket with a pull request of its own. If the account was changed by mistake, configure the former one again and restart the gateway.',
  nextBranchMoved:
    'Every version of this ticket goes to that branch, so neither approving again nor another version helps. Stop the ticket and ask again in the thread: that opens a new ticket with a branch of its own. If its commit was pushed already, it stays public in the agent’s fork.',
  nextWorkflowRefused:
    'The commit brings a workflow file to the agent’s fork that is not there yet: one of this change, or one the repository changed since it was forked. Sign the agent’s account in again with that scope: gh auth login --scopes workflow, with GH_CONFIG_DIR set to the folder work.github.gh_config_dir names. Your approval of the change is void: decide again after that.',
  nextLoginUnusable:
    'It takes letters, digits, hyphens and underscores, 39 at most. Rename the account on GitHub, then approve the change again.',
  nextPublicUnknown:
    'Another version goes on from there, so no run was started. The gateway log has the reason, under work.change_failed. A new request by an allowed person in the thread starts one. When GitHub asked for a pause, wait a few minutes first. If it stays like this, stop the ticket: a request after that opens a new one, which starts from what the repository has.',
  nextChangeDiscarded:
    'Nothing more of it is published. If its commit was pushed already, it stays public in the agent’s fork. A new request by an allowed person in the thread starts another run.',
  nextChangeHeld:
    'It goes on by itself once changes are not held any more. Stop the ticket if it should not.',
  nextBesideChange:
    'If a change was asked for in this thread too, nobody has to ask for that again: it goes on by itself once changes are not held any more.',
  whyHasLink: 'The change adds, changes or moves a link, which cannot be shown to you',
  nextHasLink:
    'A link can lead out of the repository, so none is ever part of a change. Ask again without it, or add it yourself.',
  whyHasSubmodule: 'The change touches a submodule, which cannot be shown to you',
  nextHasSubmodule: 'Update the submodule yourself, and ask again for the rest.',
  whyHasRepository: 'The change has a repository of its own inside, a .git folder',
  nextHasRepository: 'Ask again, and say that no .git folder belongs in it.',
  whyHasSpecialFile: 'The change has something that is neither a file nor a folder',
  nextHasSpecialFile:
    'The agent’s tools cannot make that. Look for another program that writes in the gateway’s state folder, then ask again.',
  whyHasBinary: 'The change adds or changes a binary file, which cannot be shown to you',
  nextHasBinary: 'Add that file yourself, and ask again for the rest.',
  whyHasLfsPointer: 'The change touches a file that is kept in Git LFS',
  nextHasLfsPointer:
    'The agent sees only the pointer to such a file. Change the file yourself, and ask again for the rest.',
  whyHasForbiddenName:
    'The change has a file with a name that Git or another system takes for something else',
  nextHasForbiddenName: 'Ask again, and give the file another name.',
  whyPathTooLong: 'The change has a path that is too long',
  nextPathTooLong: 'Ask again for shorter names.',
  whyNotConfined: 'The change was written, but its check could not be closed off on this machine',
  nextNotConfined:
    'It was tried three times, and none of it is ready. A check needs Linux with bubblewrap allowed to run, a gateway in your own user session, and enough free memory. See to that, then ask again.',
  doCheckConfined: 'See to what the check needs, then ask again.',
  nextRunFailed:
    'No reply was posted for this run. If it was to answer, its session shows how far it got. If it was to change code, the reason is at the end of its session when the turn itself failed, and else in the gateway log, under work.change_failed. A new mention by an allowed person in the thread starts another one.',
  whyPutBack: 'It was cut off before it was done',
  nextPutBack:
    'Nobody has to ask again, unless the ticket was stopped: it starts again by itself. While changes are held, it waits until they are not.',
  whyCommitGone: 'A commit of this change is not in the gateway’s repository any more',
  nextCommitGone:
    'That happens when the folder work/repos in the gateway’s state_dir was deleted. No run can go on from there, and nothing of it can be published. Stop the ticket, then ask again in the thread: that opens a new ticket and starts from what the repository has now. If a commit was pushed already, it stays public in the agent’s fork.',
  whyNotAsApproved: 'Publishing stopped: it would not have been what you approved',
  nextNotAsApproved:
    'What is stored for this version was changed, the config names another account than you approved it for, or the ticket has an open pull request that this version did not name. Approving it again does not help. Ask for changes to get another version, or discard it. If the ticket has a pull request of the former account, or one whose fork is gone, stop the ticket and ask again in the thread. If its commit was pushed already, it stays public in the agent’s fork.',
  doStartOver: 'Stop the ticket, then ask again in the thread.',

  // One ticket
  detailLabelFor: 'Details of {thread}',
  factOpened: 'Opened',
  factRuns: 'Runs',
  factAgent: 'Agent',
  commentsTitle: 'What was decided',
  commentsLoading: 'Loading the comments…',
  commentsError: 'Could not load the comments',
  commentsEmpty: 'No comment is on record for this ticket.',
  noText: '(no text)',

  // Decisions
  decisionsTitle: 'Decisions',
  decisionsHint: 'Every comment that was decided, the latest first.',
  decisionsHintOff:
    'Comments that mention the agent or belong to an open ticket, the latest first.',
  decisionsLoading: 'Loading the decisions…',
  decisionsError: 'Could not load the decisions',
  decisionsEmpty: 'No comment has been decided yet.',
  decidedAccepted: 'Accepted',
  decidedJoined: 'Joined',
  decidedWouldAccept: 'Would accept',
  decidedRefused: 'Refused',
  decidedUnknown: 'Decided: {word}',
  notRun: 'not run',
  unnamedAccount: 'unnamed account',
  you: 'You',

  whyDirectMention: 'An allowed person mentioned the agent.',
  whyFollowUp: 'An allowed person mentioned the agent again in an open ticket’s thread.',
  whyContext: 'No mention, in an open ticket’s thread. It is context for the next run.',
  whyWouldAccept: 'An allowed person wrote it, without a mention. Nothing ran for it.',
  whyNotAPerson: 'A bot or an app wrote it.',
  whySenderNotAllowed: 'The author is not on the list of people who may ask.',
  whyEditedByOther: 'Somebody else edited the comment.',
  whyDailyLimit: 'The limit of accepted mentions in 24 hours was reached.',
  whyCommentGone: 'It was deleted before it could be read.',
  whyChangeRequest: 'An allowed person asked for a change of the code.',
  whyOwnerNote: 'You asked for another version of a change.',
  whyChangeNotAllowed: 'The author may ask questions, but not for a change.',
  whyChangeDailyLimit: 'The limit of requests for a change in 24 hours was reached.',
  whyChangeInPull: 'A change is asked for in an issue, not in a pull request.',
  whyDecisionUnknown: 'For a reason this version does not know: {word}',

  // A change of the code
  changeWriting: 'Being written',
  changeReady: 'Waiting for you',
  changeApproved: 'Approved, publishing is not finished',
  changePublished: 'Published',
  changeDiscarded: 'Discarded',
  changeSuperseded: 'Replaced by a newer request',
  changeFailed: 'Not finished',
  changeUnknown: 'In a state this version does not know: {word}',
  changeNotPublic: 'Nothing of it is public.',
  changeMayBePublic: 'It was approved, so its commit may be public in the agent’s fork already.',
  draftMayBeOpen:
    'A draft pull request may be open from it too: look in {repo} on GitHub for one from {branch}.',
  changePublic:
    'Its commit is public in the agent’s fork. Discarding the change or asking for another version does not take it back.',
  checkPassed: 'Passed',
  checkFailed: 'Failed',
  checkTimedOut: 'Did not end in time',
  checkNotStarted: 'Could not be started',
  checkUnknown: 'Ended in a way this version does not know: {word}',
  flagAutomation: 'Changes what runs by itself, or who has to review',
  flagAgentRules: 'Changes the rules agents follow in this repository',
  flagExecutable: 'Can be run as a program',
  flagHiddenText: 'Has characters that do not show or change the order of the text',
  flagUnknown: 'Pointed out by the gateway: {word}',

  // Reviewing a change
  review: 'Review change',
  reviewLabel: 'Review change for {thread}',
  reviewBack: 'Back to the ticket',
  reviewTitle: 'Change for {thread}',
  reviewLoading: 'Loading the change…',
  reviewError: 'Could not load the change',
  reviewNoneTitle: 'No change to review',
  reviewNoneBody: 'This ticket has no change of the code.',
  reviewGoneTitle: 'No such ticket',
  reviewGoneBody: 'The gateway has no ticket with this id.',
  reviewUnsupported: 'Update the gateway to review changes of the code.',

  // Where a change stands
  heldKicker: 'Changes are held',
  heldEffect: 'For now nothing is written or published.',
  newerTitle: 'Another version took the place of this one',
  newerBody: 'The decisions are off until you have seen it.',
  newerRequest: 'A newer request took the place of this one',
  newerWriting:
    'The agent is writing another version, so the decisions are off. It can be opened here once it is ready.',
  newerFailed: 'Its run left no other version. The decisions on this one are off.',
  newerShow: 'Show the new version',
  newerShowFailed: 'Show what came of it',
  standWriting: 'There is nothing to read yet. The change shows up here once its run is done.',
  standApproved:
    'The gateway pushes the commit and opens or updates the draft pull request. How it ended shows up here.',
  standApprovedHeld:
    'Publishing waits until changes are not held any more. If that takes more than 7 days from your approval, you decide again.',
  standPublished: 'It is in pull request',
  standDiscarded: 'Nothing more of it is published.',
  standDiscardedLines:
    'Nothing more of it is published. Its lines are deleted {days} days after the discard at the earliest.',
  standSuperseded: 'The version for that request can be opened here once it is ready.',
  standSupersededOver:
    'No other version has come of that request so far. You can ask for changes to this one again.',
  standTampered:
    'This version cannot be approved: what is stored is not what the gateway wrote. Ask for changes to get another one, or discard it.',
  failedTimedOut: 'The run took too long and was cancelled',
  failedNextLog:
    'The run left no change to look at. The reason is at the end of its session when the turn itself failed, and else in the gateway log, under work.change_failed. A new request by an allowed person in the thread starts another one.',

  // What approving does
  planTitle: 'What approving does',
  planTitleHeld: 'What approving would do',
  planTitleOver: 'Where it goes',
  planUnknown: 'It is not known yet whether changes are held.',
  planNew:
    'The gateway pushes this commit to a branch in {owner}’s fork, opens a draft pull request from it, and answers in {thread}.',
  planUpdate:
    'The gateway pushes this commit to the branch of pull request #{pull}, and answers in {thread}.',
  planNewHeld:
    'It is off for now. The gateway would push this commit to a branch in {owner}’s fork, open a draft pull request from it, and answer in {thread}.',
  planUpdateHeld:
    'It is off for now. The gateway would push this commit to the branch of pull request #{pull}, and answer in {thread}.',
  factRepository: 'Repository',
  factIssue: 'Asked for in',
  factInto: 'Into',
  factBranch: 'Branch',
  factCommit: 'Commit',
  factPull: 'Pull request',
  factWritten: 'Written',
  factDigest: 'Digest',
  pullNew: 'a new one, as a draft',
  pullNone: 'none on record',
  pullLabel: 'Pull request #{pull} on GitHub',
  writtenIn: 'in run {run},',
  youAsked: 'What you asked for',

  // The texts
  textsTitle: 'Texts for GitHub',
  textsHint: 'Published word for word once you approve.',
  textTitle: 'Title of the pull request',
  textBody: 'Text of the pull request',
  textReply: 'Answer in {thread}',
  textReplyHint: 'The gateway puts the link to the pull request in front of it.',
  textCommit: 'Commit message',
  textNone: '(empty)',
  textsKept: 'Pull request #{pull} keeps the title and text it has.',
  marksHint:
    'A mark such as {mark} stands for a character that shows nothing or turns the text around. The gateway adds some itself, so that GitHub does not act on a name or a command.',

  // The check
  checkTitle: 'Check',
  checkNone: 'No check ran for this version.',
  checkExit: 'exit {code}',
  checkStopped:
    'It was stopped before it ended. That happens when it needs too much memory or disk.',
  checkLate: 'It was stopped at its time limit.',
  checkTook: 'took {duration}',
  tookMs: '{ms} ms',
  tookSeconds: '{count} s',
  tookMinutes: '{minutes} min {seconds} s',
  outputTitle: 'Output',
  outputCut: 'The middle was left out: only the start and the end are kept.',
  outputEmpty: 'It printed nothing.',

  // The files
  filesTitle: 'Files',
  filesSum_one: '{count} file, +{added} −{removed}',
  filesSum_other: '{count} files, +{added} −{removed}',
  filesList: 'Changed files',
  filesSkip: 'Skip the files',
  fileAdded: 'added',
  fileModified: 'modified',
  fileDeleted: 'deleted',
  fileRenamed: 'renamed',
  fileAbout: '{status}, {added} added and {removed} removed lines',
  fileFrom: 'Was {path}',
  fileLong: 'Closed at first, as {count} lines changed.',
  fileNoLines: 'No line changed.',
  fileDiffers:
    'These lines are not all of it: the gateway counted {added} added and {removed} removed ones.',
  linesOf: 'Changed lines of {path}',
  linesLoading: 'Loading the lines…',
  linesError: 'Could not load the lines of this file',
  linesUnavailable: 'The gateway cannot read them from its copy of the repository now.',
  linesNotKept:
    'These lines can no longer be read here. Those of a version that was discarded or replaced, and never approved, are kept for {days} days.',
  lineAdded: 'Added, line {number}:',
  lineRemoved: 'Removed, line {number}:',

  // Deciding
  decideTitle: 'Your decision',
  decideJump: 'Go to your decision',
  decideOff: 'The decisions are off, as another version took the place of this one.',
  decideOffline: 'The decisions are off until the connection is back.',
  decideTampered: 'This version cannot be approved.',
  decideNote:
    'You asked for this version in your own words. Check that the texts and the files do not repeat them.',
  decideHeldShort: 'Held: {why}.',
  decideHeldDiscard: 'Discarding works.',
  approveNew: 'Approve and open draft pull request',
  approveUpdate: 'Approve and update pull request',
  ask: 'Ask for changes',
  discard: 'Discard',
  unlockTitle: 'Unlock this browser to decide',
  unlockBody:
    'Only the gateway’s owner may decide, and until you unlock it the gateway cannot tell this browser from an agent’s connection.',
  unlockHow:
    'Run this in your terminal and open the link it prints, or paste the owner secret here.',
  unlockNothing: 'Nothing was decided.',

  approveTitleNew: 'Open a draft pull request?',
  approveTitleUpdate: 'Update pull request #{pull}?',
  approveBody: 'The commit and the texts for GitHub on this page become public.',
  approveFinal: 'You cannot undo it.',
  approveFinalWhy: 'A commit that was pushed stays in the agent’s fork.',
  confirmFailed: 'The checks failed (exit {code}). You are publishing it anyway.',
  confirmStopped:
    'The checks were stopped before they ended, as happens when they need too much memory or disk. You are publishing it anyway.',
  confirmTimedOut: 'The checks were stopped at their time limit. You are publishing it anyway.',
  confirmNotStarted:
    'The checks could not be started, so nothing was checked. You are publishing it anyway.',
  confirmNoCheck: 'No check ran for this version. You are publishing it anyway.',
  confirmUnseen_one: 'The lines of {count} file were never in view.',
  confirmUnseen_other: 'The lines of {count} files were never in view.',
  confirmMore: 'and {count} more',
  approveConfirm: 'Approve',
  approveAnyway: 'Approve anyway',
  approveCancel: 'Cancel',
  approveWorking: 'Approving…',

  askTitle: 'Ask for changes',
  askBody:
    'Your words start another run of the agent. This version can no longer be approved then.',
  askBodyOver: 'Your words start another run of the agent.',
  askPrivate:
    'The agent reads your words and may repeat them in what becomes public, so write nothing private.',
  askField: 'What should be different?',
  askTooLong: 'At most {max} characters. These are {count}.',
  askSend: 'Send',
  askCancel: 'Cancel',
  askWorking: 'Sending…',

  discardTitle: 'Discard this change?',
  discardBody:
    'Nothing more of it is published, and a later version does not start from it. You cannot undo it.',
  discardBodyLines:
    'Nothing more of it is published, and a later version does not start from it. Its lines can be read here for at least {days} more days. You cannot undo it.',
  discardConfirm: 'Discard change',
  discardCancel: 'Keep it',
  discardWorking: 'Discarding…',

  overTitle: 'This version is not up for a decision any more',
  overBody: 'It was replaced, changed or decided on while this was open. Nothing was sent.',
  decideHeld: 'Nothing was decided, as changes are held. {why}. {fix}',
  decideOther:
    'Nothing was decided: what the gateway has now is not what you read. Read it again first.',
  decideTooLate: 'Nothing was decided: this version does not wait for it any more. It is: {state}.',
  decideGone: 'Nothing was decided: the gateway has no such change any more.',
  decideNotSigned: 'Nothing was signed, so nothing was sent.',
  decideNotSent:
    'Nothing was sent: the question was closed, replaced or cut off before it was confirmed.',
  decideRefused: 'Nothing was decided. {message}',
  decideNotConnected: 'Nothing was decided, as there was no connection to the gateway.',
  decideUnsure:
    'This try was not taken. An earlier one was never confirmed and may have gone through: look at the change before you go on.',
  decideUnproved:
    'Nothing was decided: the gateway could not tell this connection from an agent’s.',
  decideSlow: 'Not confirmed yet. You can leave: the page shows where the change stands.',
  decideFailed:
    'The gateway did not confirm it: {message}. Look at the change before you try again.',

  // Stop
  stop: 'Stop ticket',
  stopLabel: 'Stop ticket {thread}',
  stopTitle: 'Stop the ticket for {thread}?',
  stopQueued: 'The waiting run does not start.',
  stopRunning: 'The run in progress is cancelled and its answer is not posted.',
  stopReplying:
    'The saved answer is not posted. A reply that is already on its way to GitHub at that moment can still appear.',
  stopPublishing:
    'Nothing more of the change is published. What was pushed already, or is on its way to GitHub at that moment, stays there.',
  stopAnswered: 'What was posted stays on GitHub.',
  stopNeedsYou: 'No run is going. The ticket leaves this list.',
  stopFinal:
    'The ticket ends and posts nothing more. You cannot undo it: only a new mention by an allowed person in the thread opens a new ticket.',
  stopForget:
    'Later tickets in this thread start without its earlier comments and replies. Deleting those on GitHub alone does not do that.',
  stopConfirm: 'Stop ticket',
  stopWorking: 'Stopping…',
  stopCancel: 'Keep it',
  stopClose: 'Close',
  stopSlow: 'Not confirmed yet. You can close this. You will still be told how it ended.',
  stopDone: 'The ticket for {thread} is stopped.',
  stopAlready: 'The ticket for {thread} had already ended. Nothing was changed.',
  stopEndedTitle: 'This ticket has ended',
  stopEndedBody: 'It was stopped while this was open. There is nothing left to stop.',
  stopGone: 'The gateway has no such ticket any more.',
  stopFailed:
    'The gateway did not confirm the stop: {message}. Check the ticket before you try again.',
  stopRefusedTitle: 'Unlock this browser to stop a ticket',
  stopRefusedBody:
    'Only the gateway’s owner may stop a ticket, and until you unlock it the gateway cannot tell this browser from an agent’s connection. Nothing was stopped.',
  stopRefusedHow:
    'Run this in your terminal and open the link it prints, or paste the owner secret here. Then press Stop ticket again.',
  stopUnlock: 'Unlock this browser',

  // On Home and in the Inbox
  waitingChange: 'Change ready for review',
  waitingGroupHint: 'Each opens where you deal with it.',

  // Whole-page states
  unsupportedTitle: 'Not available on this gateway',
  unsupportedBody: 'Update the gateway to answer mentions on GitHub.',
  unavailable: 'GitHub work did not start in this gateway. The gateway log says why.',
  refused: 'This connection is an agent’s, and GitHub work is the gateway owner’s.',
} as const)
