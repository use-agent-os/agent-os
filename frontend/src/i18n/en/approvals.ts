import { defineNamespace } from '../registry'

export const approvals = defineNamespace('approvals', {
  // The three permission modes (permissions.mode), as every surface names them.
  modeAskLabel: 'Ask',
  modeAskDesc:
    'Asks you before every change, such as editing a file or running a command. Reading is never asked about.',
  modeAutoLabel: 'Auto',
  modeAutoDesc:
    'Everyday work runs without asking. You are still asked before anything that cannot be undone, and before secret files such as .env or SSH keys are touched.',
  modeBypassLabel: 'Bypass permissions',
  modeBypassDesc: 'Nothing asks first, except moving money.',
  modeBypassWarning:
    'With Bypass permissions the agent can delete files, run any command and read your secrets without checking with you. Only moving money still asks, and the AgentOS wallet, vault and its own settings stay off limits. Use it only while you are watching.',
  modeDefaultLabel: 'Default',
  modeDefaultNamed: 'Default ({mode})',
  modeDefaultDesc: 'Follows the permission mode in Settings.',
} as const)
