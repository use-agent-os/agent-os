/**
 * GitHub work (views/github), in the words that are this app's own: where it
 * is found, the connection, and what proves that the app is the owner's. All
 * else on the page is said by both apps, in the console's `webGithub` catalog.
 */
export const github = {
  'sidebar.github': 'GitHub',
  'settings.shortcuts.github': 'Open GitHub work',

  'github.loading': 'Loading GitHub work',
  'github.connecting': 'Connecting to the gateway',
  'github.tryAgain': 'Try again',
  'github.notConnected': 'Not connected',
  'github.lastKnown': 'Last known',
  'github.offline.body': 'This page comes back by itself once the gateway answers again.',
  'github.openNeedsYou': 'Open “Needs you” in the toolbar',
  'github.copyConfig': 'Copy the example config',
  'github.configCopied': 'Example config copied',

  // Nothing can be read: the gateway holds the connection, or refuses it.
  'github.enroll.title': 'This Mac is waiting to be paired',
  'github.enroll.title.refused': 'The gateway does not accept this Mac',
  'github.enroll.rest': 'Nothing can be read or stopped here meanwhile.',
  'github.openGatewaySettings': 'Open Settings › Gateway',
  'github.busy.title': 'An agent command was running when the app connected',
  'github.busy.body':
    'The gateway took this connection for the agent’s, as it could not tell the two apart, and refuses it until the app connects again. Wait for the command to finish, then reconnect.',
  'github.reconnect': 'Reconnect',
  'github.reconnecting': 'Reconnecting…',

  // A ticket can be read, but this app cannot prove that it is the owner's.
  'github.locked.title': 'This app cannot stop the ticket',
  'github.locked.title.decide': 'This app cannot decide on the change',
  'github.locked.nothing': 'Nothing was stopped.',
  'github.locked.why': 'The gateway cannot tell this app from an agent’s connection.',
  'github.locked.console':
    'Stop the ticket in the web console. Run this on the gateway’s machine and open the link it prints:',
  'github.locked.console.decide':
    'Decide in the web console, if the gateway runs with one. Run this on the gateway’s machine and open the link it prints:',
  'github.locked.pair':
    'Or pair this Mac, if the gateway is on another machine and not behind an SSH tunnel.',
  'github.locked.pairGuide': 'How to pair a Mac',
  // With spaces that do not break: the arrow never starts a line.
  'github.locked.adopted':
    'Or stop the gateway where it was started, then press Restart in Settings\u00a0›\u00a0Gateway.',
  'github.locked.managed': 'Or restart the gateway in Settings\u00a0›\u00a0Gateway.',
  'github.locked.local':
    'Or, if the gateway runs on this Mac, let the app run it: stop the gateway where it was started, then set Run mode to Managed in Settings\u00a0›\u00a0Gateway.',

  'github.check.late': 'The gateway has not answered since the app connected again.',
  'github.check.late.rest': 'What is shown is from before, and no ticket can be stopped yet.',

  'github.check.late.rest.change': 'What is shown is from before, and nothing can be decided yet.',

  'github.stop.offline':
    'The app is not connected to the gateway. The ticket can be stopped once it is.',
  'github.stop.checking':
    'The app has connected again. The ticket can be stopped once the gateway has answered.',

  // Deciding on a change of the code
  'github.decide.checking':
    'The app has connected again. The decisions are off until the gateway has answered.',
  // What the Touch ID sheet says: "AgentOS is trying to …"
  'github.approve.reason': 'publish change {attempt} of the GitHub ticket {ticket}',
  'github.approve.declined': 'It was not confirmed on this Mac, so nothing was sent.',
  'github.approve.notSent': 'The approval was not sent. {message}',
} as const
