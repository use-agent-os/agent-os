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
  'github.offline.body': 'This page comes back by itself once the gateway answers again.',
  'github.openNeedsYou': 'Open “Needs you” in the toolbar',
  'github.copyConfig': 'Copy the example config',
  'github.configCopied': 'Example config copied',

  // Nothing can be read: the gateway holds the connection, or refuses it.
  'github.enroll.title': 'This Mac is waiting to be paired',
  'github.enroll.body':
    'The gateway answers only paired devices, so nothing can be read or stopped here yet. Settings › Gateway says what is missing.',
  'github.openGatewaySettings': 'Open Settings › Gateway',
  'github.busy.title': 'An agent command was running when the app connected',
  'github.busy.body':
    'The gateway took this connection for the agent’s, as it could not tell the two apart, and refuses it until the app connects again. Wait for the command to finish, then reconnect.',
  'github.reconnect': 'Reconnect',
  'github.reconnecting': 'Reconnecting…',

  // A ticket can be read, but this app cannot prove that it is the owner's.
  'github.locked.title': 'This app cannot stop the ticket',
  'github.locked.nothing': 'Nothing was stopped.',
  'github.locked.adopted':
    'Only the gateway’s owner may stop one. This gateway was started outside the app, so it cannot tell the app from an agent’s connection.',
  'github.locked.adopted.do':
    'Stop it where it was started, then press Restart in Settings › Gateway. A gateway that the app starts itself knows the app.',
  'github.locked.managed':
    'Only the gateway’s owner may stop one, and this gateway did not take the app for the owner’s.',
  'github.locked.managed.do': 'Restart the gateway in Settings › Gateway.',
  'github.locked.external':
    'Only the gateway’s owner may stop one. Through an SSH tunnel or a proxy, or on this Mac, the gateway cannot tell the app from an agent’s connection.',
  'github.locked.external.do':
    'Pair this Mac, so that its own key proves it is you. The gateway has to ask for paired devices, and it does not work through an SSH tunnel.',
  'github.locked.pairGuide': 'How to pair a Mac',
  'github.locked.console':
    'Or stop it in the web console. Run this on the gateway’s machine and open the link it prints:',

  'github.stop.offline':
    'The app is not connected to the gateway. The ticket can be stopped once it is.',
} as const
