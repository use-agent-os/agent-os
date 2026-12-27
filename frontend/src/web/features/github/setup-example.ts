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

export const GUIDE_URL = 'https://github.com/use-agent-os/agent-os/blob/main/docs/github-work.md'
