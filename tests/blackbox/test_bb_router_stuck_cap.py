"""Opt-in: the Pilot Router's stuck-step cap on a live gateway (#3867).

A real ``agentos gateway run`` process, real turns over its WebSocket, and
the real router step with a Pilot strategy that hangs in synchronous code
(``tests/fakes/hanging_router_gateway.py``, the one piece that reaches into
the process). The model is the stub: the cap is about router threads, not
the provider, so the run needs no credentials.

It waits on the gateway's own clock (one routing timeout per stuck turn) and
boots a gateway of its own, so it stays out of the default run::

    AGENTOS_GATEWAY_ROUTER_STUCK_E2E=1 uv run pytest -m llm_gateway \\
        tests/blackbox/test_bb_router_stuck_cap.py -s

What the gateway did is read from three places: the events and the stub's
requests (which model answered), the decision log the gateway writes (why
the router step fell back), and the launcher's control port (router threads
and stuck steps inside the process).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import pytest
from bb_client import WsClient, connect
from bb_gateway import HERE, TOKEN, Gateway, start_gateway, stop_gateway
from bb_stub_llm import StubModel, last_user_text, start_stub_model

pytestmark = pytest.mark.llm_gateway

OPT_IN = "AGENTOS_GATEWAY_ROUTER_STUCK_E2E"
HANGING_ROUTER_LAUNCHER = HERE.parent / "fakes" / "hanging_router_gateway.py"
# Long against a turn's own cost (well under 0.1 s against the stub), so "the
# skipped turn did not wait for the router" is not a close call on a busy host.
ROUTING_TIMEOUT_S = 2.0
UNROUTED_MODEL = "stub-model"
TIER_MODELS = {f"c{n}": f"stub-tier-c{n}" for n in range(4)}
TIMED_OUT = f"Pilot Router timed out after {ROUTING_TIMEOUT_S:g}s"
POLL_S = 0.05
SETTLE_TIMEOUT_S = 30.0


def _config(stub_base_url: str) -> str:
    tiers = "\n".join(
        f'[agentos_router.tiers.{tier}]\nprovider = "openai"\nmodel = "{model}"\n'
        for tier, model in TIER_MODELS.items()
    )
    return f"""\
[llm]
provider = "openai"
base_url = {json.dumps(stub_base_url)}
model = "{UNROUTED_MODEL}"
api_key = "bb-stub-key"

[agentos_router]
enabled = true
strategy = "pilot-v1"
rollout_phase = "full"
routing_timeout_seconds = {ROUTING_TIMEOUT_S}

{tiers}
# One model call per turn: the turn's own.
[sessions]
auto_title = false

[auth]
mode = "token"
token = {json.dumps(TOKEN)}

[updates]
notify = false

[x_search]
enabled = false
base_url = "https://127.0.0.1/v1"
"""


@dataclass
class HungGateway:
    gateway: Gateway
    stub: StubModel
    control_port: int

    def _control(self, path: str, *, post: bool = False) -> dict[str, Any]:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.control_port}{path}",
            data=b"" if post else None,
            method="POST" if post else "GET",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=10) as response:
            return dict(json.loads(response.read()))

    def state(self) -> dict[str, Any]:
        return self._control("/state")

    def release(self) -> dict[str, Any]:
        return self._control("/release", post=True)

    def router_record(self, session_key: str) -> dict[str, Any]:
        """The router step's record in the decision log entry of a session's turn."""
        deadline = time.monotonic() + SETTLE_TIMEOUT_S
        while True:
            for path in sorted((self.gateway.root / "logs").glob("decisions-*.jsonl")):
                for line in path.read_text(encoding="utf-8").splitlines():
                    entry = json.loads(line)
                    if entry.get("session_key") != session_key:
                        continue
                    for record in entry.get("pipeline_steps") or []:
                        if record.get("step_name") == "apply_agentos_router":
                            return dict(record)
            if time.monotonic() >= deadline:
                raise AssertionError(f"no router record for {session_key} in the decision log")
            time.sleep(POLL_S)

    def wait_state(self, **expected: int) -> dict[str, Any]:
        deadline = time.monotonic() + SETTLE_TIMEOUT_S
        while True:
            state = self.state()
            if all(state[name] == value for name, value in expected.items()):
                return state
            if time.monotonic() >= deadline:
                raise AssertionError(f"expected {expected}, the gateway reports {state}")
            time.sleep(POLL_S)


@pytest.fixture
def hung_gateway(tmp_path: Path) -> Iterator[HungGateway]:
    if os.environ.get(OPT_IN) != "1":
        pytest.skip(f"set {OPT_IN}=1 to run the live stuck router step check")
    # The Pilot strategy the launcher patches imports these at module level.
    # Looked up, not imported: this suite loads nothing of the gateway's.
    missing = [name for name in ("onnxruntime", "tokenizers") if find_spec(name) is None]
    if missing:
        pytest.skip(f"the Pilot Router needs {missing} (install the recommended extra)")
    stub = start_stub_model()
    control_file = tmp_path / "router-hang-control"
    launcher = (sys.executable, str(HANGING_ROUTER_LAUNCHER), str(control_file))
    try:
        gateway = start_gateway(stub.base_url, _config(stub.base_url), launcher=launcher)
    except BaseException:
        stub.close()
        raise
    try:
        port = int(control_file.read_text(encoding="ascii"))
        yield HungGateway(gateway=gateway, stub=stub, control_port=port)
        blocked = gateway.blocked_connections()
        assert blocked == [], f"the gateway tried to reach a non-loopback host: {blocked}"
        assert stub.unexpected_requests() == []
    finally:
        stop_gateway(gateway)
        stub.close()


@dataclass
class Turn:
    session_key: str
    elapsed_s: float
    done: dict[str, Any]
    models: list[str]


async def _run_turn(client: WsClient, stub: StubModel, message: str) -> Turn:
    """Send ``message`` in a session of its own and wait for the reply."""
    session = await client.call("sessions.create", {"agentId": "main"})
    key = session["key"]
    await client.call("sessions.messages.subscribe", {"key": key})

    def mine(event: dict[str, Any], name: str) -> bool:
        payload = event.get("payload") or {}
        return event["event"] == name and key in (payload.get("session_key"), payload.get("key"))

    started = time.monotonic()
    sent = await client.call("chat.send", {"sessionKey": key, "message": message})
    assert sent["status"] == "accepted", sent
    await client.wait_event(lambda e: mine(e, "task.succeeded"), timeout=60)
    elapsed = time.monotonic() - started
    done = next(e["payload"] for e in client.events if mine(e, "session.event.done"))
    models = [
        str(request.body["model"])
        for request in stub.completions()
        if message in last_user_text(request.body)
    ]
    return Turn(session_key=key, elapsed_s=elapsed, done=done, models=models)


async def test_stuck_router_steps_are_capped_and_routing_resumes(
    hung_gateway: HungGateway,
) -> None:
    hung = hung_gateway
    before = hung.state()
    cap = before["max_stuck_steps"]
    assert cap == 4, "the shipped default; the issue names it"
    assert (before["stuck_steps"], before["router_threads"]) == (0, 0)
    evidence: list[str] = [f"boot: {before}"]

    client = await connect(hung.gateway.ws_url, TOKEN)
    try:
        # Every turn up to the cap starts a router step, waits out the routing
        # timeout, and is answered by the unrouted model. Its thread stays.
        for n in range(1, cap + 1):
            turn = await _run_turn(client, hung.stub, f"stuck turn {n}: explain a hash map")
            state = hung.wait_state(stuck_steps=n)
            record = hung.router_record(turn.session_key)
            evidence.append(
                f"stuck turn {n}: {turn.elapsed_s:.3f}s model={turn.models} "
                f"reason={record['fallback_reason']!r} {state}"
            )
            assert turn.done["text"] == "ok"
            assert turn.models == [UNROUTED_MODEL] and turn.done["model"] == UNROUTED_MODEL
            # An asyncio timer may fire a clock tick early; never a tenth early.
            assert turn.elapsed_s >= ROUTING_TIMEOUT_S * 0.9
            assert (record["applied"], record["fallback_reason"]) == (False, TIMED_OUT)
            assert (state["router_threads"], state["classify_started"]) == (n, n)
            assert state["classify_finished"] == 0

        # At the cap the router is skipped: no thread, no classify call, no
        # wait for the timeout. The turn is still answered, unrouted.
        at_cap = hung.state()
        for n in (1, 2):
            turn = await _run_turn(client, hung.stub, f"skipped turn {n}: explain a hash map")
            state = hung.state()
            record = hung.router_record(turn.session_key)
            evidence.append(
                f"skipped turn {n}: {turn.elapsed_s:.3f}s model={turn.models} "
                f"reason={record['fallback_reason']!r} {state}"
            )
            assert turn.done["text"] == "ok"
            assert turn.models == [UNROUTED_MODEL] and turn.done["model"] == UNROUTED_MODEL
            assert record["applied"] is False
            assert record["fallback_reason"] == (
                f"Pilot Router skipped: {cap} earlier router steps are still stuck"
            )
            assert turn.elapsed_s < ROUTING_TIMEOUT_S
            # Not the process's whole thread count: its executors grow on their own.
            for name in ("stuck_steps", "router_threads", "classify_started"):
                assert state[name] == at_cap[name] == cap, (name, state)

        # The hang ends: every stuck thread returns and is forgotten.
        hung.release()
        state = hung.wait_state(stuck_steps=0, router_threads=0, classify_finished=cap)
        evidence.append(f"released: {state}")

        # Routing is back: the next turn is classified and sent to a tier.
        turn = await _run_turn(
            client, hung.stub, "routed turn: design a distributed database in detail"
        )
        state = hung.wait_state(classify_finished=cap + 1, router_threads=0)
        record = hung.router_record(turn.session_key)
        evidence.append(
            f"routed turn: {turn.elapsed_s:.3f}s model={turn.models} "
            f"tier={record['routed_tier']} source={record['routing_source']} {state}"
        )
        assert turn.done["text"] == "ok"
        assert (record["applied"], record["fallback_reason"]) == (True, None)
        assert turn.models == [TIER_MODELS[record["routed_tier"]]]
        assert turn.done["model"] == turn.models[0]
        assert state["stuck_steps"] == 0
    finally:
        await client.close()
        print("\n" + "\n".join(evidence))  # shown with -s: the run's evidence

    log = hung.gateway.log_path.read_text(encoding="utf-8", errors="replace")
    assert log.count(TIMED_OUT) == cap
    assert log.count("earlier router steps are still stuck") == 2


async def test_gateway_stops_cleanly_while_router_steps_are_stuck(
    hung_gateway: HungGateway,
) -> None:
    # Stuck steps run on daemon threads, so they must not hold up shutdown.
    hung = hung_gateway
    client = await connect(hung.gateway.ws_url, TOKEN)
    try:
        for n in (1, 2):
            await _run_turn(client, hung.stub, f"stuck turn {n}: explain a hash map")
        state = hung.wait_state(stuck_steps=2)
        assert state["router_threads"] == 2 and state["released"] is False
    finally:
        await client.close()

    started = time.monotonic()
    # Sends SIGTERM and kills only after bb_gateway.STOP_TIMEOUT_S; a second
    # call (the fixture's) is a no-op for a process already reaped.
    await asyncio.to_thread(stop_gateway, hung.gateway, remove=False)
    print(f"\nstopped with 2 stuck router threads in {time.monotonic() - started:.3f}s")
    log = hung.gateway.log_tail()
    assert "gateway.stopped" in log and "forced=False" in log, log
    if sys.platform != "win32":  # taskkill /F there: the exit code says nothing
        assert hung.gateway.proc.returncode == 0, log
