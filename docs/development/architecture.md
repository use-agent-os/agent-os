# Architecture

## Source layout — `src/agentos/`

Every client hits one local **gateway**; the gateway runs turns through the
shared **engine** loop, which calls the **router** to pick a model and executes
**tools** inside the **sandbox**.

| Package | Responsibility |
|---|---|
| `engine/` | Agent core state machine / turn loop (lazy public surface — import `agentos.engine.types` without dragging in the world). |
| `gateway/` | ASGI gateway: WebSocket, middleware, RPC, sessions, approvals, task runtime. |
| `agentos_router/` | Local model router — picks the cheapest capable model per turn. Default strategy `pilot-v1` (on-device ML, MiniLM+ONNX, no LLM call); alternative `llm_judge` strategy tiers each turn via a small LLM call. |
| `provider/` | Unified LLM provider abstraction (OpenRouter, Bankr, OpenAI, Anthropic, Ollama, DeepSeek, Gemini, Qwen, …). |
| `tools/` | Tool Registry + built-in tools (`ToolContext`, `RegisteredTool`, `ToolError`). |
| `sandbox/` | Layered sandbox & security grading. Safe to import at startup (no subprocess/FS probing). |
| `memory/` | Durable persistent memory + on-device embeddings. `memory/models/` holds committed ONNX weights — **do not delete**. |
| `skills/` | Six-layer skill system; bundled skills in `skills/bundled/`, experimental in `skills/exp/`. |
| `channels/` | Channel adapters: Terminal, WebSocket, Slack, Discord, Telegram, and others. |
| `cli/` | Typer CLI. Entry points: `agentos` → `cli.main:app`, `gateway` → `cli.main:gateway_app`. A new root command gets a row in `ROOT_COMMANDS` (`cli/lazy_group.py`), not `app.add_typer` in `main.py`; `tests/test_cli/test_cli_lazy_root.py` fails if a command is missing from the table or its summary differs from the command's own help. |
| `mcp/`, `mcp_server/` | MCP client + AgentOS-as-MCP-server. |
| `onboarding/` | First-run setup / provider selection. |
| `scheduler/` | Cron / scheduled agent work. |
| `search/` | Built-in web search + content extraction. |
| `session/`, `persistence/` | Session state and SQLite/SQLModel storage (migrations under top-level `migrations/`). |
| `session_messaging/` | One session reaching another: who may (`policy`), how a message joins a busy session (`queue_modes`), sending (`service`), the record a message travels with (`envelope`), the answer a request owes its sender (`replies`), and the durable outbox of results owed to another session (`outbox`). A leaf: imports nothing else from `agentos` (the tools' adapter is `tools/session_access.py`). |
| `work/` | GitHub mentions answered as tickets: which comments ask for work (`policy`), the `gh` client (`github`), the order of read, run, reply and restart (`engine`), the text going in and out (`prompt`, `reply`), what a change of the code is (`change`, locked by `CHANGES_AVAILABLE`), the git repository changes are made from (`repository`), how `git` and `gh` are started so that a cancel ends them (`process`), and the way of an approved change to GitHub (`publish`). A leaf: imports nothing else from `agentos`; `gateway/work_wiring.py` gives it storage, turns and the outbox, `gateway/work_change.py` is the run that writes a change, and `gateway/work_checks.py` runs the owner's check on it. |
| `safety/`, `identity/`, `health/`, `observability/` | Guardrails, identity, health checks, structured logging/metrics. |

Docs live in `docs/` (`docs/README.md` is the index); helper scripts in `scripts/`.
