"""One full chat turn through a real gateway and the stub model."""

from __future__ import annotations

from bb_client import connect
from bb_contract import CONTRACT
from bb_gateway import TOKEN, Gateway
from bb_stub_llm import StubModel, last_user_text


async def test_chat_turn_streams_deltas_and_ends_in_done(
    live_gateway: Gateway, stub_model: StubModel
) -> None:
    marker = stub_model.script("turn", "Hello ", "from ", "the stub")
    client = await connect(live_gateway.ws_url, TOKEN)
    try:
        session = await client.call("sessions.create", {"agentId": "main"})
        key = session["key"]
        subscribed = await client.call("sessions.messages.subscribe", {"key": key})
        assert subscribed["subscribed"] is True
        assert subscribed["in_flight_run"] is None

        sent = await client.call("chat.send", {"sessionKey": key, "message": f"hi {marker}"})
        assert sent["status"] == "accepted", sent
        task_id = sent["task_id"]

        def mine(event: dict) -> bool:
            payload = event.get("payload") or {}
            return payload.get("session_key") == key or payload.get("key") == key

        await client.wait_event(lambda e: mine(e) and e["event"] == "task.succeeded", timeout=60)
        events = [e for e in client.events if mine(e)]
    finally:
        await client.close()

    names = [e["event"] for e in events]
    stream = [n.removeprefix("session.event.") for n in names if n.startswith("session.event.")]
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

    unknown = [n for n in names if CONTRACT.knows_event(n) is False]
    assert unknown == [], f"events missing from the exported contract: {unknown}"

    calls = [r for r in stub_model.completions() if marker in last_user_text(r.body)]
    assert len(calls) == 1
    assert calls[0].body["model"] == "stub-model"
    assert calls[0].body["stream"] is True
