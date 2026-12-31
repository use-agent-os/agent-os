export const mcp = {
  'settings.section.mcp': 'MCP',
  'settings.section.mcp.blurb':
    'Outside tool servers (Model Context Protocol) the gateway connects to for your agents.',
  'settings.section.mcp.keywords':
    'mcp model context protocol server servers external tools stdio streamable http sse transport connect disconnect reconnect oauth sign in runtime',

  'settings.mcp.refresh': 'Refresh',
  'settings.mcp.retry': 'Try again',
  'settings.mcp.console': 'Open web console',

  'settings.mcp.statusFailed': 'Could not read the state of the servers',
  'settings.mcp.statusMissing':
    'This gateway does not report the state of its MCP servers. Update the engine to see it.',
  'settings.mcp.conflict':
    'The configuration changed after you started editing. Your changes are shown on top of the newer settings. Check them before you save.',
  'settings.mcp.conflict.keep': 'Keep my changes',
  'settings.mcp.duplicates':
    'Two servers have the same name, so they cannot be changed here. Give each its own name in config.toml.',

  'settings.mcp.runtime': 'MCP client',
  'settings.mcp.runtime.row': 'Use MCP servers',
  'settings.mcp.runtime.help':
    'Off disconnects every server once you save and keeps their settings.',

  'settings.mcp.servers': 'Servers',
  'settings.mcp.servers.blurb':
    'The switch is a saved setting: a disabled server is never connected. Disconnect is for now only: the gateway connects the server again when it next starts.',
  'settings.mcp.empty.title': 'No MCP servers yet',
  'settings.mcp.empty.body': 'Add one in the web console, under Settings › MCP.',
  'settings.mcp.manage': 'Add or edit a server, or sign in to one, in the web console.',

  'settings.mcp.enable.label': 'Enable {name}',
  'settings.mcp.enable.stdio': 'Enabling it starts its command on the gateway’s machine.',
  'settings.mcp.connect': 'Connect',
  'settings.mcp.connect.label': 'Connect {name}',
  'settings.mcp.connecting': 'Connecting…',
  'settings.mcp.disconnect': 'Disconnect',
  'settings.mcp.disconnect.label': 'Disconnect {name}',
  'settings.mcp.disconnecting': 'Disconnecting…',
  'settings.mcp.signIn': 'Sign in…',
  'settings.mcp.signIn.label': 'Sign in to {name} in the web console',
  'settings.mcp.remove.label': 'Remove {name}',
  'settings.mcp.undo': 'Undo',
  'settings.mcp.undo.label': 'Keep {name}',

  'settings.mcp.state.connected': 'Connected',
  'settings.mcp.state.disabled': 'Disabled',
  'settings.mcp.state.disabled.help': 'Not connected until you enable it and save.',
  'settings.mcp.state.paused': 'Paused',
  'settings.mcp.state.paused.help': 'Not connected while MCP servers are switched off.',
  'settings.mcp.state.signIn': 'Sign-in needed',
  'settings.mcp.state.signIn.help': 'Its tools load once you sign in.',
  'settings.mcp.state.retrying': 'Reconnecting',
  'settings.mcp.state.disconnected': 'Disconnected for now',
  'settings.mcp.state.disconnected.help':
    'Still enabled: the gateway connects it when it next starts, or press Connect.',
  'settings.mcp.state.unknown': 'State unknown',

  'settings.mcp.unsaved': 'Not saved',
  'settings.mcp.unsaved.enable': 'Will be enabled and connected when you save.',
  'settings.mcp.unsaved.disable': 'Will be disabled and disconnected when you save.',
  'settings.mcp.unsaved.remove': 'Will be removed when you save.',

  'settings.mcp.signedIn': 'Signed in',
  'settings.mcp.signedOut': 'Not signed in',
  'settings.mcp.incomplete': 'Incomplete settings',
  'settings.mcp.args.one': '1 argument',
  'settings.mcp.args': '{n} arguments',
  'settings.mcp.tools.one': '1 tool',
  'settings.mcp.tools': '{n} tools',
  'settings.mcp.tools.show': 'Registered tools',
  'settings.mcp.tools.list': 'Registered tools of {name}',
  'settings.mcp.tools.original': 'on the server: {name}',

  'settings.mcp.retry.exited': 'The server stopped.',
  'settings.mcp.retry.boot': 'The server did not connect.',
  'settings.mcp.retry.attempts.one': '1 failed attempt.',
  'settings.mcp.retry.attempts': '{n} failed attempts.',
  'settings.mcp.retry.error': 'Last error: {message}',
  'settings.mcp.retry.next': 'Next attempt at {time}.',

  'settings.mcp.confirm.title': 'Remove {name}?',
  'settings.mcp.confirm.body':
    'Its settings are deleted and its tools leave the agents when you save. To keep the settings, disable it instead.',
  'settings.mcp.confirm.signedIn':
    'Its saved sign-in stays on the gateway. To delete that too, sign out in the web console first.',
  'settings.mcp.confirm.cancel': 'Cancel',
  'settings.mcp.confirm.remove': 'Remove',

  'settings.mcp.saving': 'Saving…',
  'settings.mcp.saved': 'MCP settings saved',
  'settings.mcp.saveNote': 'Nothing changes until you save.',
  'settings.mcp.toast.connected': '{name} connected',
  'settings.mcp.toast.disconnected': '{name} disconnected for now',
} as const
