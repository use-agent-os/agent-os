"""Full chat turns through a real gateway and the stub model.

Every result is checked against its exported result schema by
:meth:`bb_client.WsClient.call`, and every event against the exported
``EventFrame`` envelope by the client's reader (event payloads have no
exported schema yet), when the tree exports them.
"""

from __future__ import annotations

from typing import Any

from bb_client import WsClient, connect
from bb_gateway import TOKEN, Gateway
from bb_stub_llm import StubModel, ToolCall, last_user_text


async def _run_turn(client: WsClient, message: str) -> tuple[str, str, list[dict[str, Any]]]:
    """Send ``message`` in a new session; return its key, task id and events."""
    session = await client.call("sessions.create", {"agentId": "main"})
    key = session["key"]
    subscribed = await client.call("sessions.messages.subscribe", {"key": key})
    assert subscribed["subscribed"] is True
    assert subscribed["in_flight_run"] is None

    sent = await client.call("chat.send", {"sessionKey": key, "message": message})
    assert sent["status"] == "accepted", sent
    assert sent["key"] == key and sent["sessionKey"] == key, sent
    assert isinstance(sent["task_id"], str) and sent["task_id"], sent

    def mine(event: dict[str, Any]) -> bool:
        payload = event.get("payload") or {}
        return key in (payload.get("session_key"), payload.get("key"))

    await client.wait_event(lambda e: mine(e) and e["event"] == "task.succeeded", timeout=60)
    return key, sent["task_id"], [e for e in client.events if mine(e)]


def _session_stream(names: list[str]) -> list[str]:
    return [n.removeprefix("session.event.") for n in names if n.startswith("session.event.")]


async def test_chat_turn_streams_deltas_and_ends_in_done(
    live_gateway: Gateway, stub_model: StubModel
) -> None:
    marker = stub_model.script("turn", "Hello ", "from ", "the stub")
    client = await connect(live_gateway.ws_url, TOKEN)
    try:
        _key, task_id, events = await _run_turn(client, f"hi {marker}")
    finally:
        await client.close()

    names = [e["event"] for e in events]
    stream = _session_stream(names)
    # The session stream: thinking, streaming text, then exactly one terminal frame.
    assert stream[0] == "state_change", names
    assert "text_delta" in stream, names
    assert stream[-1] == "done", names
    assert stream.count("done") == 1 and "error" not in stream, names
    first_delta = stream.index("text_delta")
    last_delta = len(stream) - 1 - stream[::-1].index("text_delta")
    assert set(stream[first_delta : last_delta + 1]) == {"text_delta"}, names

    tasks = [n for n in names if n.startswith("task.")]
    assert tasks == ["task.queued", "task.running", "task.succeeded"], names
    # done is published before the task's terminal status.
    assert names.index("session.event.done") < names.index("task.succeeded")

    by_name = {e["event"]: e["payload"] for e in events}
    deltas = "".join(
        e["payload"]["text"] for e in events if e["event"] == "session.event.text_delta"
    )
    assert deltas == "Hello from the stub"
    assert by_name["session.event.done"]["text"] == "Hello from the stub"
    assert by_name["task.succeeded"]["task_id"] == task_id

    seqs = [e["payload"]["stream_seq"] for e in events if "stream_seq" in e["payload"]]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs)), seqs

    calls = [r for r in stub_model.completions() if marker in last_user_text(r.body)]
    assert len(calls) == 1
    assert calls[0].body["model"] == "stub-model"
    assert calls[0].body["stream"] is True


async def test_chat_turn_runs_a_tool_and_answers_from_its_result(
    live_gateway: Gateway, stub_model: StubModel
) -> None:
    marker = stub_model.script_steps(
        "tool-turn", ToolCall("list_dir", {"path": "."}, call_id="call_bb_list"), ("Listed.",)
    )
    client = await connect(live_gateway.ws_url, TOKEN)
    try:
        _key, task_id, events = await _run_turn(client, f"list the workspace {marker}")
    finally:
        await client.close()

    names = [e["event"] for e in events]
    stream = _session_stream(names)
    assert stream.count("tool_use_start") == 1 and stream.count("tool_result") == 1, names
    assert stream.index("tool_use_start") < stream.index("tool_result") < stream.index("done")
    by_name = {e["event"]: e["payload"] for e in events}
    start = by_name["session.event.tool_use_start"]
    result = by_name["session.event.tool_result"]
    assert (start["tool_use_id"], start["tool_name"]) == ("call_bb_list", "list_dir")
    assert (result["tool_use_id"], result["tool_name"]) == ("call_bb_list", "list_dir")
    listing = str(result["result"]).splitlines()
    assert listing, result
    assert by_name["session.event.done"]["text"] == "Listed."
    assert by_name["task.succeeded"]["task_id"] == task_id

    calls = [r for r in stub_model.completions() if marker in last_user_text(r.body)]
    assert len(calls) == 2, "one model call for the tool, one after its result"
    tool_messages = [m for m in calls[1].body["messages"] if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_messages] == ["call_bb_list"]
    # What the model is given back is what the client was shown.
    assert listing[0] in str(tool_messages[0]["content"])
