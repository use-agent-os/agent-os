export const workspace = {
  // The panel (views/workspace/WorkspacePanel.tsx).
  'workspace.title': 'Workspace',
  'workspace.region': 'Workspace panel',
  'workspace.tab.files': 'Files',
  'workspace.tab.browser': 'Browser',
  'workspace.tab.session': 'Session',
  'workspace.scope.files': 'workspace, read-only',
  'workspace.scope.browser': 'browser, view only',
  'workspace.scope.session': 'subagents and changes',
  'workspace.scope.title': 'The {agent} agent in this conversation',
  'workspace.scope.unbound': 'No conversation is open. Files shows the main agent.',
  'workspace.expand': 'Expand over the window',
  'workspace.dock': 'Dock beside the chat',
  'workspace.dock.noRoom': 'No room beside the chat at this window size',
  'workspace.dock.noChat': 'The panel docks beside a chat in Chat mode',
  'workspace.close': 'Close panel',
  'workspace.resize': 'Resize workspace panel',
  'workspace.toggle.show': 'Show workspace panel',
  'workspace.toggle.hide': 'Hide workspace panel',

  // Tool rows in the transcript lead into the panel (views/chat/ChatView.tsx).
  'workspace.open.files': 'Open in Files',
  'workspace.open.files.path': 'Open {path} in Files',
  'workspace.open.browser': 'Open in Browser',
  'workspace.notice.outside': '{path} is outside the workspace',
  'workspace.notice.hidden': '{path} is a hidden path and is not shown in Files',

  // Both tabs: the too-old, turned-off and attach states.
  'workspace.openSettings': 'Open Settings',

  // Both tabs, while the gateway cannot be reached (views/workspace/offline.tsx).
  'workspace.offline.body': 'The gateway is not running. Start it from the sidebar.',
  'workspace.offline.lost': 'Not connected to the gateway',
  'workspace.offline.lost.body': 'This tab comes back by itself once the gateway answers again.',

  // Shared parts (views/workspace/parts.tsx), used by both tabs.
  'workspace.cmd.copy': 'Copy command',
  'workspace.cmd.copied': 'Command copied',
  'workspace.copyFailed': 'Could not copy',
  'workspace.banner.dismiss': 'Dismiss',
} as const
