export const approvals = {
  'settings.section.approvals': 'Approvals',
  'settings.section.approvals.blurb': 'How much your agents may do before they check with you.',
  'settings.section.approvals.keywords':
    'approvals approval permissions permission mode default ask auto bypass prompts confirm allow run commands',

  'settings.approvals.mode': 'Permission mode',
  'settings.approvals.mode.blurb': 'Your default on this gateway. Chats set to Default follow it.',
  'settings.approvals.scope':
    'A chat or a scheduled job with its own mode keeps it. A new agent job takes this mode when it is created, but never more than Auto: Bypass permissions has to be chosen for that job. What already waits for your answer is not touched. It stays in its chat and in Needs you.',
  'settings.approvals.unset': 'Not set on this gateway, which then uses Auto.',
  'settings.approvals.legacy':
    'permissions.mode is not set. An older setting, permissions.default_mode, stands for {mode}.',

  'settings.approvals.retry': 'Try again',
  'settings.approvals.unauthorized':
    'The gateway does not let this app read its settings. Check the connection under Settings › Gateway, then try again.',
  'settings.approvals.invalid':
    'The gateway did not report a permission mode this app understands, so none is shown and nothing can be changed here. Read it again, or check permissions in config.toml.',
  'settings.approvals.noRevision':
    'This gateway is too old to protect a newer setting from being overwritten. Update the engine to change the mode here.',

  'settings.approvals.conflict':
    'The configuration changed after you picked a mode. The gateway now has {saved}, and your change to {picked} is not saved.',
  'settings.approvals.conflict.keep': 'Keep my change',

  'settings.approvals.saveNote': 'Nothing changes until you save.',
  'settings.approvals.saving': 'Saving…',
  'settings.approvals.saved': 'Permission mode saved',
  'settings.approvals.failed.stale':
    'Not saved: the configuration changed meanwhile. Check the mode, then save again.',
  'settings.approvals.failed.blocked':
    'Not saved: config.toml changed outside AgentOS. Restart the gateway, then try again.',
  'settings.approvals.failed.refused':
    'Not saved: the gateway takes this only from its owner, and this connection has not proved that it is yours. Set the mode in the web console or with agentos config set permissions.mode.',
  'settings.approvals.failed.invalid': 'Not saved: the gateway did not accept the mode. {message}',
  'settings.approvals.failed': 'Could not confirm the save: {message}',

  'settings.approvals.confirm.title': 'Make Bypass permissions the default?',
  'settings.approvals.confirm.cancel': 'Cancel',
  'settings.approvals.confirm.save': 'Save as default',
} as const
