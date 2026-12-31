export const mcp = {
  'settings.section.mcp': 'MCP',
  'settings.section.mcp.blurb':
    'Outside tool servers (Model Context Protocol) the gateway connects to for your agents.',
  'settings.section.mcp.keywords':
    'mcp model context protocol server servers external tools stdio streamable http sse transport add edit connect disconnect reconnect oauth sign in runtime',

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
  'settings.mcp.empty.body':
    'Add a remote server by its address, or a local one by the command that starts it.',
  'settings.mcp.manage': 'You sign in to a server on its own page, in your browser.',
  'settings.mcp.add': 'Add server',

  'settings.mcp.enable.label': 'Enable {name}',
  'settings.mcp.enable.stdio': 'That runs its command on the gateway’s computer.',
  'settings.mcp.connect': 'Connect',
  'settings.mcp.connect.label': 'Connect {name}',
  'settings.mcp.connecting': 'Connecting…',
  'settings.mcp.disconnect': 'Disconnect',
  'settings.mcp.disconnect.label': 'Disconnect {name}',
  'settings.mcp.disconnecting': 'Disconnecting…',
  'settings.mcp.signIn': 'Sign in…',
  'settings.mcp.signIn.label': 'Sign in to {name} in your browser',
  'settings.mcp.signIn.starting': 'Opening…',
  'settings.mcp.signIn.waiting':
    'Finish the sign-in in your browser. If you closed the page or said no there, cancel and start again.',
  'settings.mcp.signIn.token':
    'If the web console asks for the gateway’s token on the way back, enter it and the sign-in goes on.',
  'settings.mcp.signIn.connecting': 'Signed in. The gateway is loading its tools.',
  'settings.mcp.signIn.cancel': 'Cancel sign-in',
  'settings.mcp.signIn.cancel.label': 'Cancel the sign-in to {name}',
  'settings.mcp.signIn.noConsole':
    'A sign-in comes back through the gateway’s web console, and the app did not find it at its usual address. Use Open web console above and sign in there.',
  'settings.mcp.signIn.noPage':
    'The gateway gave no sign-in page for this server. Try again, or sign in from the web console.',
  'settings.mcp.signIn.notOpened':
    'The browser did not open. Try again, or sign in from the web console.',
  'settings.mcp.signIn.expired': 'The sign-in was not finished in time. Start it again.',
  'settings.mcp.signIn.refused':
    'The sign-in was refused in the browser. Start it again to allow access.',
  'settings.mcp.signIn.failed': 'The gateway could not finish the sign-in. Start it again.',
  'settings.mcp.signOut': 'Sign out',
  'settings.mcp.signOut.label': 'Sign out of {name}',
  'settings.mcp.signingOut': 'Signing out…',
  'settings.mcp.edit.label': 'Edit {name}',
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
  'settings.mcp.unsaved.add': 'Will be added when you save.',
  'settings.mcp.unsaved.edit': 'Its new settings apply when you save.',
  'settings.mcp.unsaved.paused': 'It is not connected while MCP servers are switched off.',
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
  'settings.mcp.confirm.signedIn': 'Its saved sign-in is deleted from the gateway too.',
  'settings.mcp.confirm.cancel': 'Cancel',
  'settings.mcp.confirm.remove': 'Remove',

  'settings.mcp.saving': 'Saving…',
  'settings.mcp.saved': 'MCP settings saved',
  'settings.mcp.saveNote': 'Nothing changes until you save.',
  'settings.mcp.saveNote.renamed':
    'Nothing changes until you save. Save the new name before you remove another server.',
  'settings.mcp.problem.mixed':
    'One save cannot both remove a server and rename another. Undo one of the two and save it on its own.',
  'settings.mcp.problem.name':
    'A new or renamed server has a name that another one already has. Edit it and choose a different name.',

  'settings.mcp.sheet.add': 'Add MCP server',
  'settings.mcp.sheet.edit': 'Edit {name}',
  'settings.mcp.sheet.blurb': 'Nothing is saved or connected before you press Save on the page.',
  'settings.mcp.sheet.kept': 'A setting this form does not show stays as it is.',
  'settings.mcp.sheet.cancel': 'Cancel',
  'settings.mcp.sheet.apply': 'Apply',
  'settings.mcp.sheet.gone':
    'This server is no longer in the gateway’s settings. Close the form and add it again if you still need it.',
  'settings.mcp.sheet.stdio':
    'The gateway runs this command as a program on its own computer, with the rights the gateway has, each time it connects. Add only a command you trust.',
  'settings.mcp.preset': 'Start from',
  'settings.mcp.preset.custom': 'Custom',
  'settings.mcp.preset.custom.blurb': 'An address or a command of your own.',
  'settings.mcp.preset.oauth':
    'You sign in on the provider’s page, in your browser, after you save.',
  'settings.mcp.preset.guide': 'Setup guide',
  'settings.mcp.preset.existing': 'Already set up as {name}. Applying this form edits that server.',

  'settings.mcp.field.name': 'Name',
  'settings.mcp.field.name.help': 'Letters, numbers, dots, dashes and underscores.',
  'settings.mcp.field.name.saved':
    'A saved server still has this name. Choose another, or save that change first.',
  'settings.mcp.field.name.mixed': 'Save the removal first, then rename this server.',
  'settings.mcp.field.transport': 'Transport',
  'settings.mcp.field.url': 'Server URL',
  'settings.mcp.field.oauth': 'Use OAuth',
  'settings.mcp.field.oauth.help':
    'Sign in on the server’s own page instead of sending a fixed header.',
  'settings.mcp.field.headers': 'Headers (JSON)',
  'settings.mcp.field.headers.help':
    'Sent with every request. A saved secret shows as [redacted]: leave it so to keep it.',
  'settings.mcp.field.headers.show': 'Show headers',
  'settings.mcp.field.headers.hide': 'Hide headers',
  'settings.mcp.field.command': 'Command',
  'settings.mcp.field.args': 'Arguments',
  'settings.mcp.field.args.help':
    'Separated by spaces. Put an argument that contains spaces in quotes.',
  'settings.mcp.field.cwd': 'Working directory',
  'settings.mcp.field.cwd.help':
    'A folder on the gateway’s computer. It must exist. Empty uses the gateway’s own.',
  'settings.mcp.field.env': 'Environment (JSON)',
  'settings.mcp.field.env.help':
    'Added to the program’s environment. A saved secret shows as [redacted]: leave it so to keep it.',
  'settings.mcp.field.env.show': 'Show environment',
  'settings.mcp.field.env.hide': 'Hide environment',
  'settings.mcp.field.env.json': 'Enter a JSON object, such as {"MODE": "read"}.',
  'settings.mcp.field.env.values': 'Every value must be text in quotes.',
  'settings.mcp.field.env.names': 'A variable needs a name, without an equals sign.',
  'settings.mcp.field.env.masked': 'Enter the value of {name}. No saved secret has this name.',
  'settings.mcp.field.connectTimeout': 'Connect timeout (seconds)',
  'settings.mcp.field.connectTimeout.help': 'Empty uses the gateway’s own.',
  'settings.mcp.field.connectTimeout.range': 'Enter up to 600 seconds, or leave it empty.',
  'settings.mcp.field.deferLoading': 'Deferred loading',
  'settings.mcp.field.deferLoading.help':
    'A deferred tool costs no context until the agent looks it up with tool_search.',
  'settings.mcp.field.deferLoading.auto': 'Automatic: when there are many tools',
  'settings.mcp.field.deferLoading.true': 'Always',
  'settings.mcp.field.deferLoading.false': 'Never',
  'settings.mcp.field.include': 'Allowed tools',
  'settings.mcp.field.include.help':
    'One name or pattern per line, such as read_*. Empty allows every tool.',
  'settings.mcp.field.exclude': 'Blocked tools',
  'settings.mcp.field.exclude.help':
    'One per line. A tool named here is blocked even if it is allowed too.',
  'settings.mcp.filter.names':
    'Allowed and blocked tools go by the server’s own names: read_file, not mcp_read_file.',
  'settings.mcp.filter.tools': 'Tools registered now, by the server’s names',
  'settings.mcp.field.timeout': 'Tool timeout (seconds)',
  'settings.mcp.toast.connected': '{name} connected',
  'settings.mcp.toast.disconnected': '{name} disconnected for now',
  'settings.mcp.toast.signedIn': 'Signed in to {name}',
  'settings.mcp.toast.signedOut': 'Signed out of {name}',
} as const
