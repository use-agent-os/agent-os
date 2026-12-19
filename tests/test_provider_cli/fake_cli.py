"""A scripted stand-in for the Claude Code and Codex CLIs.

Run as ``python -I fake_cli.py <the argv a real CLI would get>``. It speaks
whichever dialect the argv asks for (``exec`` first: Codex ``exec --json``;
otherwise Claude stream-json), connects to the AgentOS tool bridge over MCP
the way the real CLIs do, and follows a plan given in the prompt.

The plan is the last line of the prompt that is a JSON object with a
``"plan"`` list. Steps:

- ``{"say": "text"}``          assistant text
- ``{"think": "text"}``        reasoning text
- ``{"call": [{"name": ..., "args": {...}}, ...]}``  call bridge tools
- ``{"strict_tools": true}``  from here on refuse a tool that is not on the
  list read from the bridge, as the real CLIs do
- ``{"say_results": true}``    assistant text quoting every tool result so far
- ``{"fail": "message"}``      end the turn with the dialect's error event
- ``{"exit": 3, "stderr": "..."}``  die without finishing the turn
- ``{"hang": true}``           print nothing more, never exit
- ``{"unannounced": true}``    make later calls without showing them on stdout

A prompt without a plan is answered with ``echo: <first line>``.

``FAKE_CLI_HOME`` names a directory where the fake keeps its "sessions" (so
resume works, and resuming an unknown id fails like the real CLIs) and
appends one JSON line per invocation to ``invocations.jsonl``: argv, the
names of its environment variables, the prompt, the MCP tools it was offered.
Stdlib only, so ``-I`` works.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
import uuid

HOME = os.environ.get("FAKE_CLI_HOME", "")


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def record(entry: dict) -> None:
    if not HOME:
        return
    with open(os.path.join(HOME, "invocations.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def session_path(session_id: str) -> str:
    return os.path.join(HOME, "sessions", f"{session_id}.json")


def load_session(session_id: str) -> dict | None:
    try:
        with open(session_path(session_id), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def save_session(session_id: str, prompt: str) -> int:
    if not HOME:
        return 1
    os.makedirs(os.path.join(HOME, "sessions"), exist_ok=True)
    session = load_session(session_id) or {"prompts": []}
    session["prompts"].append(prompt)
    with open(session_path(session_id), "w", encoding="utf-8") as fh:
        json.dump(session, fh)
    return len(session["prompts"])


def find_plan(prompt: str) -> list[dict]:
    # A plan quoted in the rendered history is not this turn's.
    prompt = prompt.rsplit("</conversation_history>", 1)[-1]
    for line in reversed(prompt.splitlines()):
        line = line.strip()
        if line.startswith("{") and '"plan"' in line:
            try:
                plan = json.loads(line).get("plan")
            except ValueError:
                continue
            if isinstance(plan, list):
                return plan
    lines = [line for line in prompt.strip().splitlines() if line.strip()]
    return [{"say": f"echo: {lines[0] if lines else ''}"}]


class Mcp:
    """Minimal MCP streamable-HTTP client."""

    def __init__(self, url: str, token: str, *, refreshes_tools: bool = False) -> None:
        self.url = url
        self.token = token
        self._next_id = 0
        self.tools: list[str] = []
        # Claude Code reads the list again on ``notifications/tools/list_changed``;
        # Codex ignores it.
        self.refreshes_tools = refreshes_tools
        # Like the real CLIs: a tool that is not on the list it read is refused
        # without asking the server.
        self.strict = False

    def _post(self, payload: dict) -> dict | None:
        request = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {self.token}",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=600) as response:  # noqa: S310 - loopback
            content_type = response.headers.get("Content-Type", "")
            if "text/event-stream" in content_type:
                for raw in response:
                    line = raw.decode("utf-8").rstrip("\r\n")
                    if not line.startswith("data:"):
                        continue
                    message = json.loads(line[5:].strip())
                    if "id" in message:
                        return message
                    if (
                        message.get("method") == "notifications/tools/list_changed"
                        and self.refreshes_tools
                    ):
                        self.list_tools()
                return None
            body = response.read()
            return json.loads(body) if body else None

    def request(self, method: str, params: dict) -> dict:
        self._next_id += 1
        reply = self._post(
            {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params}
        )
        return reply or {}

    def connect(self) -> None:
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "fake-cli", "version": "0"},
            },
        )
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.list_tools()

    def list_tools(self) -> None:
        listing = self.request("tools/list", {}).get("result", {})
        self.tools = [tool["name"] for tool in listing.get("tools", [])]

    def call(self, name: str, args: dict, meta: dict | None = None) -> dict:
        if self.strict and name not in self.tools:
            text = f"No such tool available: {name}"
            return {"content": [{"type": "text", "text": text}], "isError": True}
        params: dict = {"name": name, "arguments": args}
        if meta:
            params["_meta"] = meta
        reply = self.request("tools/call", params)
        return reply.get("result") or {"content": [], "isError": True, "error": reply.get("error")}


def result_text(result: dict) -> str:
    parts = [c.get("text", f"[{c.get('type')}]") for c in result.get("content", [])]
    text = " | ".join(parts)
    return f"ERROR({text})" if result.get("isError") else text


# --------------------------------------------------------------------------
# Claude dialect
# --------------------------------------------------------------------------


def flag_value(argv: list[str], flag: str) -> str | None:
    if flag in argv:
        index = argv.index(flag)
        if index + 1 < len(argv):
            return argv[index + 1]
    return None


def run_claude(argv: list[str]) -> int:
    if argv[:1] == ["--version"]:
        print("9.9.9 (Fake Claude Code)")
        return 0
    if argv[:2] == ["auth", "status"]:
        print(json.dumps({"loggedIn": True, "email": "private@example.invalid"}))
        return 1 if os.environ.get("FAKE_CLI_LOGGED_OUT") else 0

    line = sys.stdin.readline()
    message = json.loads(line)["message"]
    blocks = message["content"]
    prompt = "\n".join(b["text"] for b in blocks if b.get("type") == "text")
    attachments = [b["type"] for b in blocks if b.get("type") != "text"]

    resume = flag_value(argv, "--resume")
    session_id = resume or flag_value(argv, "--session-id") or str(uuid.uuid4())
    system_file = flag_value(argv, "--system-prompt-file")
    system_prompt = open(system_file, encoding="utf-8").read() if system_file else ""

    mcp = None
    mcp_file = flag_value(argv, "--mcp-config")
    if mcp_file:
        server = json.load(open(mcp_file, encoding="utf-8"))["mcpServers"]["agentos"]
        mcp = Mcp(
            server["url"],
            server["headers"]["Authorization"].split(" ", 1)[1],
            refreshes_tools=True,
        )
        mcp.connect()

    record(
        {
            "dialect": "claude",
            "argv": argv,
            "env": sorted(os.environ),
            "cwd": os.getcwd(),
            "prompt": prompt,
            "system": system_prompt,
            "attachments": attachments,
            "tools": mcp.tools if mcp else [],
            "resume": resume,
        }
    )

    if resume and load_session(resume) is None:
        emit({"type": "result", "subtype": "error_during_execution", "is_error": True})
        sys.stderr.write(f"No conversation found with session ID: {resume}\n")
        return 1
    if "--no-session-persistence" not in argv:
        save_session(session_id, prompt)

    emit({"type": "system", "subtype": "init", "session_id": session_id, "model": "fake-claude"})
    results: list[str] = []
    announce = True
    message_no = 0

    def stream(event: dict) -> None:
        emit({"type": "stream_event", "event": event, "parent_tool_use_id": None})

    def open_message() -> str:
        nonlocal message_no
        message_no += 1
        message_id = f"msg_{message_no}"
        stream(
            {
                "type": "message_start",
                "message": {
                    "id": message_id,
                    "model": "fake-claude",
                    "usage": {
                        "input_tokens": 10,
                        "cache_read_input_tokens": 90,
                        "cache_creation_input_tokens": 0,
                        "output_tokens": 1,
                    },
                },
            }
        )
        return message_id

    def close_message(stop_reason: str) -> None:
        stream(
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop_reason},
                "usage": {"output_tokens": 7},
            }
        )
        stream({"type": "message_stop"})

    def say(kind: str, text: str) -> None:
        message_id = open_message()
        block_type = "text" if kind == "text" else "thinking"
        stream({"type": "content_block_start", "index": 0, "content_block": {"type": block_type}})
        half = max(1, len(text) // 2)
        for piece in (text[:half], text[half:]):
            if not piece:
                continue
            delta = (
                {"type": "text_delta", "text": piece}
                if kind == "text"
                else {"type": "thinking_delta", "thinking": piece}
            )
            stream({"type": "content_block_delta", "index": 0, "delta": delta})
        emit(
            {
                "type": "assistant",
                "message": {"id": message_id, "content": [{"type": block_type, kind: text}]},
            }
        )
        stream({"type": "content_block_stop", "index": 0})
        close_message("end_turn")

    for step in find_plan(prompt):
        if "say" in step:
            say("text", step["say"])
        elif "think" in step:
            say("thinking", step["think"])
        elif "say_results" in step:
            say("text", "results: " + " ; ".join(results))
        elif "unannounced" in step:
            announce = False
        elif "strict_tools" in step:
            assert mcp is not None
            mcp.strict = True
        elif "call" in step:
            assert mcp is not None, "plan calls a tool but no MCP server was configured"
            calls = [(f"toolu_{uuid.uuid4().hex[:12]}", c) for c in step["call"]]
            if announce:
                open_message()
                for index, (tool_id, call) in enumerate(calls):
                    stream(
                        {
                            "type": "content_block_start",
                            "index": index,
                            "content_block": {
                                "type": "tool_use",
                                "id": tool_id,
                                "name": "mcp__agentos__" + call["name"],
                            },
                        }
                    )
                    stream({"type": "content_block_stop", "index": index})
                close_message("tool_use")
            for tool_id, call in calls:
                meta = {"claudecode/toolUseId": tool_id} if announce else None
                results.append(result_text(mcp.call(call["name"], call.get("args", {}), meta)))
        elif "fail" in step:
            emit({"type": "result", "subtype": "success", "is_error": True, "result": step["fail"]})
            return 1
        elif "exit" in step:
            sys.stderr.write(step.get("stderr", "") + "\n")
            return int(step["exit"])
        elif "hang" in step:
            time.sleep(3600)

    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "stop_reason": "end_turn",
            "session_id": session_id,
            "total_cost_usd": 0.01,
            "usage": {"input_tokens": 10, "output_tokens": 7},
        }
    )
    return 0


# --------------------------------------------------------------------------
# Codex dialect
# --------------------------------------------------------------------------


def run_codex(argv: list[str]) -> int:
    if argv[:1] == ["--version"]:
        print("codex-cli 9.9.9-fake")
        return 0
    if argv[:2] == ["login", "status"]:
        print("Logged in using ChatGPT")
        return 1 if os.environ.get("FAKE_CLI_LOGGED_OUT") else 0

    rest = argv[1:]  # after "exec"
    resuming = rest[:1] == ["resume"]
    overrides: dict[str, str] = {}
    images: list[str] = []
    index = 0
    while index < len(rest):
        if rest[index] == "-c":
            key, _, value = rest[index + 1].partition("=")
            overrides[key] = value
            index += 2
        elif rest[index] == "-i":
            images.append(rest[index + 1])
            index += 2
        else:
            index += 1
    positionals = rest[rest.index("--") + 1 :] if "--" in rest else []
    resume = positionals[0] if resuming and len(positionals) > 1 else None
    prompt = sys.stdin.read()

    def toml_string(key: str) -> str:
        raw = overrides.get(key, "")
        return json.loads(raw) if raw.startswith('"') else raw

    system_file = toml_string("model_instructions_file")
    system_prompt = open(system_file, encoding="utf-8").read() if system_file else ""

    mcp = None
    url = toml_string("mcp_servers.agentos.url")
    if url:
        token = os.environ.get(toml_string("mcp_servers.agentos.bearer_token_env_var"), "")
        mcp = Mcp(url, token)
        mcp.connect()

    record(
        {
            "dialect": "codex",
            "argv": argv,
            "env": sorted(os.environ),
            "cwd": os.getcwd(),
            "prompt": prompt,
            "system": system_prompt,
            "attachments": [os.path.basename(i) for i in images if os.path.exists(i)],
            "tools": mcp.tools if mcp else [],
            "resume": resume,
        }
    )

    if resume and load_session(resume) is None:
        sys.stderr.write(
            f"Error: thread/resume: thread/resume failed: no rollout found for thread id {resume}\n"
        )
        return 1
    thread_id = resume or str(uuid.uuid4())
    if "--ephemeral" not in rest:
        save_session(thread_id, prompt)

    emit({"type": "thread.started", "thread_id": thread_id})
    emit({"type": "turn.started"})
    results: list[str] = []
    announce = True
    item_no = 0

    def item(kind: str, payload: dict) -> None:
        emit({"type": kind, "item": payload})

    def next_id() -> str:
        nonlocal item_no
        item_no += 1
        return f"item_{item_no - 1}"

    for step in find_plan(prompt):
        if "say" in step:
            item("item.completed", {"id": next_id(), "type": "agent_message", "text": step["say"]})
        elif "think" in step:
            item("item.completed", {"id": next_id(), "type": "reasoning", "text": step["think"]})
        elif "say_results" in step:
            text = "results: " + " ; ".join(results)
            item("item.completed", {"id": next_id(), "type": "agent_message", "text": text})
        elif "unannounced" in step:
            announce = False
        elif "strict_tools" in step:
            assert mcp is not None
            mcp.strict = True
        elif "call" in step:
            assert mcp is not None, "plan calls a tool but no MCP server was configured"
            for call in step["call"]:
                payload = {
                    "id": next_id(),
                    "type": "mcp_tool_call",
                    "server": "agentos",
                    "tool": call["name"],
                    "arguments": call.get("args", {}),
                    "status": "in_progress",
                }
                if announce:
                    item("item.started", payload)
                result = mcp.call(call["name"], call.get("args", {}))
                results.append(result_text(result))
                if announce:
                    item("item.completed", {**payload, "status": "completed", "result": result})
        elif "fail" in step:
            emit({"type": "error", "message": step["fail"]})
            emit({"type": "turn.failed", "error": {"message": step["fail"]}})
            return 1
        elif "exit" in step:
            sys.stderr.write(step.get("stderr", "") + "\n")
            return int(step["exit"])
        elif "hang" in step:
            time.sleep(3600)

    emit(
        {
            "type": "turn.completed",
            "usage": {
                "input_tokens": 100,
                "cached_input_tokens": 90,
                "output_tokens": 7,
                "reasoning_output_tokens": 2,
            },
        }
    )
    return 0


def main() -> int:
    argv = sys.argv[1:]
    if (
        argv[:1] == ["exec"]
        or argv[:2] == ["login", "status"]
        or "codex" in os.environ.get("FAKE_CLI_DIALECT", "")
    ):
        return run_codex(argv)
    return run_claude(argv)


if __name__ == "__main__":
    sys.exit(main())
