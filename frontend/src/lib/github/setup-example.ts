/** The `[work]` example of docs/github-work.md, word for word (a test compares them). */
export const CONFIG_EXAMPLE = `[work]
enabled = true
agent_id = "helper"

[work.github]
repo = "acme/site"
gh_config_dir = "~/.config/gh/agentos-helper"
account_id = 1234567
allowed_users = [{ id = 7654321, login = "alice" }]
`

/** Step 1 and step 2 of the guide, line for line (the same test). */
export const SIGN_IN = [
  'export GH_CONFIG_DIR=~/.config/gh/agentos-helper',
  'gh auth login',
  "gh api user --jq '{id, login}'        # the account id for the config",
  "gh api users/alice --jq '{id, login}' # the id of each person who may ask",
  'unset GH_CONFIG_DIR',
] as const
export const ADD_AGENT = [
  'agentos agents add helper --skills ""',
  'agentos agents list                   # shows the workspace folder',
  'git clone https://github.com/acme/site.git <workspace folder>/site',
] as const

/** Makes the gateway take an edit of the config file. */
export const RELOAD = 'agentos config reload'
/** The same for a setting that is read at the start alone. */
export const APPLY_COMMANDS = [RELOAD, 'agentos gateway restart'] as const

export const GUIDE_URL = 'https://github.com/use-agent-os/agent-os/blob/main/docs/github-work.md'
