// The workspace panel's Browser tab (views/browser). `<code>…</code>` marks a
// span the view draws as inline code; it is never injected as HTML. The
// command chip's copy label and toast, and the banner's dismiss, are the
// shared parts' own (`workspace.*`).
export const browser = {
  'browser.controls': 'Browser controls',
  'browser.back': 'Back',
  'browser.forward': 'Forward',
  'browser.reload': 'Reload',
  'browser.address': 'Address',
  'browser.address.placeholder': 'Enter a web address',
  'browser.address.invalid': 'That is not a web address. Try example.com.',
  'browser.openExternal': 'Open in your browser',
  'browser.openSettings': 'Open Settings',

  'browser.tabs': 'Tabs in the agent’s browser',
  'browser.tabs.more': 'More tabs open',
  'browser.tabs.more.title': 'More tabs are open than are listed here.',
  'browser.tab.untitled': 'Untitled',

  'browser.stage': 'Picture of the page',
  'browser.zoom': 'Page size',
  'browser.zoom.fit': 'Fit',
  'browser.zoom.actual': '100%',

  'browser.live': 'Live',
  'browser.stalled': 'Not updating',
  'browser.stalled.title': 'The last read of the page failed',
  'browser.paused': 'Paused',
  'browser.paused.title': 'Paused while this tab or the window is hidden',
  'browser.frame.time': 'Picture taken at {time}',
  'browser.frame.size': 'Size of the picture, in pixels',
  'browser.frame.alt': 'The agent’s browser showing {title}',
  'browser.frame.altUntitled': 'The agent’s browser',
  'browser.viewOnly.short': 'View only',
  'browser.viewOnly.long': 'View only: clicks and typing stay with the agent.',

  'browser.noSession.title': 'Open a conversation to see its browser',
  'browser.noSession.body':
    'Each conversation has a browser of its own. This tab shows the one for the conversation on screen.',
  'browser.outdated.title': 'Update the engine to watch the browser',
  'browser.outdated.body':
    'This engine is older than the browser view. Update it in Settings › About.',
  'browser.disabled.title': 'The browser is turned off',
  'browser.disabled.body':
    'Set <code>browser.enabled = true</code> in the gateway configuration. Settings › Advanced shows where the file is.',
  'browser.notInstalled.title': 'The browser engine is not installed',
  'browser.notInstalled.body':
    'Run this on the machine the gateway runs on. This tab notices when it is there.',
  'browser.attach.title': 'Attach mode needs your consent',
  'browser.attach.body':
    'Attach mode lets the agent drive your own browser, signed-in sites included. To allow it, set <code>browser.attach_confirmed = true</code> in the gateway configuration.',
  'browser.notRunning.title': 'No browser running',
  'browser.notRunning.body':
    'The agent starts this conversation’s browser when it opens a page. You can start it now.',
  'browser.notRunning.bodyNoStart':
    'The agent starts this conversation’s browser when it opens a page.',
  'browser.start': 'Start browser',
  'browser.starting': 'Starting…',
  'browser.startFailed': 'Could not start the browser: {message}',
  'browser.statusFailed.title': 'Could not reach the browser',
  'browser.statusFailed.body': 'The gateway did not say whether this conversation has a browser.',
  'browser.loading': 'Checking the browser',
  'browser.pending': 'Waiting for the first picture',

  'browser.blank.title': 'Blank page',
  'browser.blank.body': 'Enter an address above, or ask the agent to open a page.',
  'browser.withheld.title': 'Page not shown',
  'browser.withheld.body':
    'This page is on a private or internal address, so no picture of it is taken. The address above is still where the agent is.',
  'browser.frameError.title': 'Could not load the picture',
  'browser.frameError.body':
    'The browser is running, but the gateway returned no picture of the page.',

  'browser.refreshFailed': 'Could not refresh the page.',
  'browser.refreshFailed.since': 'Showing the picture from {time}.',
  'browser.action.blocked': 'That address is blocked by the browser’s rules.',
  'browser.action.blocked.rest': 'The page did not change.',
  'browser.action.notRunning': 'The browser is no longer running.',
  'browser.action.outdated': 'This engine is too old for that.',
  'browser.action.outdated.rest': 'Update it in Settings › About.',
  'browser.action.disabled': 'The browser was turned off in the gateway configuration.',
  'browser.action.failed': 'Could not do that: {message}',
} as const
