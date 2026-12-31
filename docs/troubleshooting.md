# Troubleshooting

Start with:

```sh
agentos doctor
agentos doctor --json
agentos gateway status
```

The Web UI's Settings › Health at
<http://127.0.0.1:18791/control/settings/health> also reports readiness and
recovery steps when the gateway is running.

## `agentos` Command Not Found

After `uv tool install`, open a new terminal or run:

```sh
uv tool update-shell
```

Check the executable:

```sh
command -v agentos
```

On Windows PowerShell:

```powershell
where.exe agentos
```

## Gateway Is Not Running

Start it:

```sh
agentos gateway run
```

Or use the managed background process:

```sh
agentos gateway start --json
agentos gateway status
```

Open:

```text
http://127.0.0.1:18791/control/
```

For a focused gateway guide, see [`gateway.md`](gateway.md).

## Port Already In Use

`agentos gateway run` ends with exit code 1 and
`Gateway could not start: cannot listen on 127.0.0.1:18791: ...` when another
program has the port. `agentos gateway start` ends the same way and prints that
reason and the path of the log.

Use another port:

```sh
agentos gateway run --port 18792
```

Or stop the managed gateway:

```sh
agentos gateway stop
```

## Provider Not Configured

Run:

```sh
agentos onboard
agentos providers list
agentos providers configure openrouter
```

Use environment-variable secrets:

```sh
export OPENAI_API_KEY="sk-..."
agentos configure provider --provider openai --api-key-env OPENAI_API_KEY
```

## Router Dependency Problems

If Pilot Router cannot load, AgentOS can still run with direct model
routing. To disable the router:

```sh
agentos configure router --router disabled
agentos gateway restart
```

On Windows, ONNX Runtime may need the Visual C++ Redistributable for Visual
Studio 2015-2022 x64. The portable installer and the PowerShell source
installer install it via `winget`; the `uv tool install` path does not.

If logs show `DLL load failed`:

1. Install the
   [Visual C++ Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist)
   (2015-2022 x64).
2. Restart the shell and gateway.

### Router Degraded or Pinned to One Tier

A missing or incomplete ONNX model bundle is the usual cause. From a source
checkout:

```sh
git lfs pull --include="src/agentos/agentos_router/models/**"
```

Then rebuild and reinstall. Release installs ship the bundle in the wheel.

To use the `llm_judge` strategy instead (no local model files), pick it during
onboarding or set:

```toml
[agentos_router]
strategy = "llm_judge"
```

Restart the gateway after changing the file. See
[`configuration.md`](configuration.md#router-strategy).

## Search Does Not Work

Inspect search providers:

```sh
agentos search list
agentos search status
```

Use DuckDuckGo for a no-key path:

```sh
agentos configure search --search-provider duckduckgo
```

Use Brave with a key:

```sh
export BRAVE_SEARCH_API_KEY="..."
agentos configure search --search-provider brave --api-key-env BRAVE_SEARCH_API_KEY
```

## Browser Tool Not Found or Not Working

The browser tool stays hidden until the `agent-browser` binary is installed:

```sh
npm install -g agent-browser
agent-browser install          # downloads Chromium
```

On Debian, Ubuntu, or Docker, also install system libraries:

```sh
agent-browser install --with-deps
```

`agentos doctor` reports whether the binary and Chromium are present.

A gateway started by the desktop app, launchd or systemd does not inherit your
shell's `PATH`, so AgentOS also looks in the usual npm global directories: the
newest nvm and fnm Node versions, Volta, pnpm, Bun, Homebrew (`/opt/homebrew/bin`,
`/usr/local/bin`) and `~/.npm-global/bin`. If your install lives somewhere else,
set the path explicitly:

```toml
[browser]
binary_path = "/path/to/agent-browser"   # output of `which agent-browser`
```

### Headless Chromium Gets Blocked

Some sites detect headless Chromium and serve CAPTCHAs or refuse to load.
Do not try to solve CAPTCHAs. Switch to `web_search` / `web_fetch`, or use
[attach mode](features/browser.md#attach-consent) with a signed-in Chrome.

### Attach Mode Will Not Connect

Start Chrome with a debug port on localhost:

```sh
# macOS
/Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome \
  --remote-debugging-port=9222

# Linux
google-chrome --remote-debugging-port=9222
```

Then set both the port and the consent flag:

```toml
[browser]
cdp_port = 9222
attach_confirmed = true
```

The port alone is not enough. `attach_confirmed = true` is required because
attach mode can drive whatever the Chrome session is logged into.

## Channel Config Saved but Channel Is Offline

Restart the gateway after editing channel config:

```sh
agentos gateway restart
agentos channels status <name> --json
```

For webhook channels, confirm the gateway is reachable from the provider and
that callback secrets match.

## A Tool Was Denied

Check sandbox and permission state:

```sh
agentos sandbox status
agentos doctor
```

For one-shot runs, choose an explicit
[permission mode](approvals-and-permissions.md#permission-modes):

```sh
agentos agent --permissions ask -m "Read only"
agentos agent --permissions auto -m "Ordinary work runs; risky work asks"
agentos agent --permissions bypass -m "Trusted local automation"
```

`agentos agent` is unattended unless you pass `--interactive`, so a call its
mode asks about fails there instead of waiting. If a script that used
`--permissions bypass` now reads secret files or runs `rm -rf` without the old
refusal, that flag changed meaning: pass `--permissions auto` (see
[Migrating from the older settings](approvals-and-permissions.md#migrating-from-the-older-settings)).

## The Agent Says a Tool Is Restricted

An agent may say that `exec_command` or `apply_patch` is "restricted by session
instructions". That sentence is the model's own text, not a gateway message.
Check these in order; none of them needs a change of permission mode.

**1. Did a tool call fail?** Open the turn in the web console and look at its
tool rows, or export the session. Use JSON, because the Markdown export leaves
tool calls out:

```sh
agentos sessions export <session-key> --format json --output session.json
```

| What the turn shows | What it means |
| --- | --- |
| `"error_class": "PolicyDenied"`, "Tool '…' not available in this context." | Tool policy refused the call. The gateway log has a `dispatch.defense_in_depth_block` line with the tool, the reason, the agent and the session. |
| `"error_class": "ToolNotFound"` | No tool with that name is available. |
| "requires human approval, but this run is unattended" | The mode wanted to ask and nobody could answer. See [who the mode applies to](approvals-and-permissions.md#who-the-mode-applies-to). |
| `"status": "approval_denied"` | An approval request was denied, by a person or by the approval settings. |
| No call to the tool at all | Nothing refused it in that turn. The tool was not offered to the model (step 2), or the model chose not to try (step 3). |

**2. Was the tool offered?** A tool that policy removes is left out of the
request, so the model never calls it and no denial is recorded. `agentos doctor`
does not check this. Look at the policy:

```sh
agentos config get tools
agentos config get agents
agentos config get permissions.mode
```

- `tools.enabled = false` removes every tool.
- `profile` set to `minimal`, `memory_only` or `messaging` includes neither
  `exec_command` nor `apply_patch`, unless `allow` or `also_allow` adds them.
  An agent's own `profile` replaces the global one.
- `deny` removes a tool by name or by group: `group:runtime` covers
  `exec_command`, `group:fs` covers `apply_patch`. A global or agent `deny`
  wins over any `allow`.
- A channel entry can carry its own `tools` policy, and a
  [scheduled job](scheduling.md#tools-beyond-the-cron-baseline) starts from a
  smaller tool set: `exec_command` only when the job is elevated, and no
  `apply_patch`.

`ask` is not on this list: it keeps both tools available and
[asks before they run](approvals-and-permissions.md#what-ask-covers).

To see what one turn was really given, turn on raw capture, send one message in
the affected session, then turn it off:

```sh
agentos diagnostics on --raw
# send one message in the affected session
agentos diagnostics off
```

The capture is `turn-calls-<date>.jsonl` in `~/.agentos/logs`, or in
`AGENTOS_TURN_CALL_LOG_DIR` or `AGENTOS_LOG_DIR` when one is set. In the
`turn_start` record, `tool_names` lists the tools the turn was offered:

```sh
grep '"kind": "turn_start"' ~/.agentos/logs/turn-calls-*.jsonl | tail -n 1
```

On Windows PowerShell:

```powershell
Select-String '"kind": "turn_start"' "$HOME\.agentos\logs\turn-calls-*.jsonl" |
  Select-Object -Last 1 -ExpandProperty Line
```

The file holds your prompts and tool output in full. Do not attach it to a
public issue.

**3. Offered, but not called?** Then the model is following text it read, or is
mistaken. Look for the wording in:

- the agent's [workspace files](agents.md#where-an-agents-workspace-is), such as
  `AGENTS.md`, `SOUL.md`, `TOOLS.md` and `MEMORY.md`. They guide the model but
  cannot grant or remove a tool;
- the project's own instruction files, if the agent read them;
- earlier messages in the session: a model may repeat a limit it stated before;
- the `llm_request` records of the same capture, whose `config.system` is the
  system prompt AgentOS built.

With the `codex_cli` provider there is one more source, which the capture does
not show. AgentOS tells Codex not to call its *built-in* shell and file patch
tools, because the
[AgentOS tools](providers-and-models.md#subscription-cli-providers) replace
them. The note says that it does not limit the AgentOS tools, but releases up to
2026.12.31 only said that shell commands and file patches are disabled. A model
can mistake that for a limit on the AgentOS `exec_command` and `apply_patch`.
Check with `agentos config get llm.provider`.

After fixing the text, start a new session with `/new`: a running one can keep
the workspace files it loaded first. Then ask for one harmless call, such as
"Run `git status` with `exec_command`". A read-only command runs without a
prompt in `ask`; a file change still asks you first.

## The Agent Seems to Forget Old Context

Long sessions may compact old history. This is expected under context pressure.

Inspect sessions:

```sh
agentos sessions show <session-key>
agentos sessions export <session-key>
```

If exact old text matters, keep it in a file, memory note, or exported session.

## A Turn Is Too Expensive or Too Slow

Try:

```sh
agentos configure router --router recommended
agentos diagnostics on
agentos cost
```

For automation:

```sh
agentos agent --max-iterations 20 --timeout 600 -m "Bounded task"
```

For large tool outputs, see
[`features/tool-compression.md`](features/tool-compression.md).

## Memory or Embeddings Not Working

Memory search uses local ONNX embeddings by default. Inspect:

```sh
agentos memory status
```

If the embedding model is not loaded, the `recommended` extra may be missing:

```sh
uv tool install --force "use-agent-os[recommended]"
```

For source installs, pull the Git LFS weights:

```sh
git lfs pull --include="src/agentos/memory/models/**"
```

If the model files are pointer stubs instead of real weights, embeddings will
not load. `agentos doctor` will report memory embeddings as FTS-only.

## Docker-Specific Issues

The shipped `Dockerfile` already sets `AGENTOS_LISTEN=0.0.0.0`. Custom images
must bind `0.0.0.0` (`--listen 0.0.0.0` or `AGENTOS_LISTEN=0.0.0.0`) so the
port mapping reaches the gateway. Binding `127.0.0.1` inside the container is
valid, but the process is then unreachable from the host.

- A wildcard bind needs enforced auth: without it the gateway logs
  `Refusing to serve: auth.mode='none'`, exits `78`, and a restart policy loops
  it. The shipped `compose.yaml` requires `AGENTOS_AUTH_TOKEN` for this reason.
- ONNX Runtime and Pilot Router may need extra system packages depending on
  the base image. The repo Dockerfile handles this; a custom image may not.
- State lives under `AGENTOS_STATE_DIR`, `/var/lib/agentos` in the shipped image.
  Mount a volume there if config and sessions should persist across restarts.

More symptoms and fixes are in
[Run the gateway in a container](container-gateway.md#troubleshooting).

## Still Stuck?

1. Run `agentos doctor` and read the findings.
2. Check the [docs index](README.md) for the feature you are using.
3. Open a
   [documentation issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
   or a [bug report](https://github.com/use-agent-os/agent-os/issues/new?template=bug_report.yml)
   on GitHub.

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
