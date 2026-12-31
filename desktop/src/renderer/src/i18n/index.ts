import { acp } from './en/acp'
import { attention } from './en/attention'
import { browser } from './en/browser'
import { files } from './en/files'
import { flows } from './en/flows'
import { github } from './en/github'
import { jobs } from './en/jobs'
import { notifications } from './en/notifications'
import { proposal } from './en/proposal'
import { quickAsk } from './en/quick-ask'
import { sessionTab } from './en/session-tab'
import { sessions } from './en/sessions'
import { settings } from './en/settings'
import { agents } from './en/settings-agents'
import { approvals } from './en/settings-approvals'
import { capabilities } from './en/settings-capabilities'
import { mcp } from './en/settings-mcp'
import { memory } from './en/settings-memory'
import { overview } from './en/settings-overview'
import { setup } from './en/setup'
import { shell } from './en/shell'
import { skills } from './en/skills'
import { theme } from './en/theme'
import { trading } from './en/trading'
import { workspace } from './en/workspace'

const en = {
  ...shell,
  ...theme,
  ...jobs,
  ...skills,
  ...sessions,
  ...settings,
  ...overview,
  ...memory,
  ...capabilities,
  ...agents,
  ...approvals,
  ...mcp,
  ...setup,
  ...notifications,
  ...trading,
  ...quickAsk,
  ...acp,
  ...attention,
  ...flows,
  ...github,
  ...files,
  ...workspace,
  ...browser,
  ...sessionTab,
  ...proposal,
} as const

export type MessageKey = keyof typeof en

/**
 * Minimal catalog lookup. Single locale for now; the shape matches the web
 * console's i18n so extra locales can slot in without touching call sites.
 * Always call inside a component or function, never at module scope.
 */
export function t(key: MessageKey): string {
  return en[key]
}
