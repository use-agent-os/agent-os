"""API keys for ``/v1`` (``[[gateway.http.api_keys]]``, ``gateway.api_keys``).

A key opens the two OpenAI-compatible endpoints and nothing else, gives no more
there than the gateway token does, and is refused like a wrong token elsewhere.
"""

from __future__ import annotations

import asyncio
import json
import tomllib
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import tomli_w
from pydantic import ValidationError
from starlette.routing import Route
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from structlog.testing import capture_logs
from typer.testing import CliRunner

from agentos.cli.main import app as cli
from agentos.gateway.agent_surface import get_agent_surface
from agentos.gateway.api_keys import API_KEY_PATHS, API_KEY_PREFIX, hash_api_key
from agentos.gateway.app import create_gateway_app
from agentos.gateway.auth_rate_limit import TOKEN_SCOPE
from agentos.gateway.config import GatewayConfig, GatewayHttpConfig
from agentos.gateway.config_commit import pending_restart_metadata, reload_config_from_disk
from agentos.gateway.inbound_hooks import HookGuards
from agentos.gateway.openai_compat import may_continue_session
from agentos.gateway.rpc_config import _restore_redacted_values
from agentos.redact import redact_terminal_output
from agentos.session.storage import SessionStorage
from agentos.tools.authority import operator_caller
from tests.test_gateway.test_openai_chat_completions import TOKEN, _body, _config, _gateway, _Models

# Fixed, so every test worker names the parametrized cases alike.
KEY = API_KEY_PREFIX + "Laptop-key_" * 4
OTHER_KEY = API_KEY_PREFIX + "Other-key_" * 4
_throttled = HookGuards.throttled
KEY_HASH, OTHER_HASH = hash_api_key(KEY), hash_api_key(OTHER_KEY)
ENTRY = {"name": "laptop", "key_hash": KEY_HASH}


def _bearer(value: str) -> dict[str, str]:
    return {"authorization": f"Bearer {value}"}


@pytest.fixture(autouse=True)
def _surface() -> Any:
    get_agent_surface().reset()
    yield
    get_agent_surface().reset()


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


@pytest.fixture
async def gw(storage: SessionStorage) -> AsyncIterator[SimpleNamespace]:
    config = _config(api_keys=[ENTRY, {"name": "other", "key_hash": OTHER_HASH}])
    gateway = await _gateway(storage, config, provider_selector=_Models())
    yield gateway
    await gateway.client.aclose()
    await gateway.runtime.shutdown()


# ── What a key opens ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("key", [KEY, OTHER_KEY], ids=["first", "second"])
async def test_a_key_lists_models_and_runs_a_turn(gw: SimpleNamespace, key: str) -> None:
    models = await gw.client.get("/v1/models", headers=_bearer(key))
    assert models.status_code == 200
    answer = await gw.client.post("/v1/chat/completions", json=_body(), headers=_bearer(key))
    assert answer.status_code == 200, answer.text
    # The gateway token still works next to it.
    assert (await gw.client.get("/v1/models")).status_code == 200


async def test_a_keys_turn_has_the_standing_a_token_turn_has(gw: SimpleNamespace) -> None:
    for headers in (_bearer(TOKEN), _bearer(KEY)):
        response = await gw.client.post("/v1/chat/completions", json=_body(), headers=headers)
        assert response.status_code == 200
    by_token, by_key = (call["tool_context"] for call in gw.model.calls)
    assert not operator_caller(by_key) and by_key.operator_origin is None
    for field in ("caller_kind", "elevated", "denied_tools", "interaction_mode", "agent_id"):
        assert getattr(by_key, field) == getattr(by_token, field), field
    assert by_key.authority_ceiling == by_token.authority_ceiling


async def test_an_agent_holding_a_key_is_refused(gw: SimpleNamespace) -> None:
    token = get_agent_surface().mint_token("agent:main:main", "main")
    response = await gw.client.get(
        "/v1/models", headers={**_bearer(KEY), "x-agentos-agent-token": token}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "agent_caller"
    with get_agent_surface().exec_window("agent:main:main"):
        response = await gw.client.get("/v1/models", headers=_bearer(KEY))
    assert response.status_code == 403


# ── What it does not open ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "presented",
    [
        KEY_HASH,
        KEY_HASH.removeprefix("sha256:"),
        KEY[:-1],
        KEY + "x",
        KEY.upper(),
        "",
        "laptop",
        "aosk_",
    ],
)
async def test_only_the_key_itself_is_accepted(gw: SimpleNamespace, presented: str) -> None:
    response = await gw.client.get("/v1/models", headers=_bearer(presented))
    assert response.status_code == 401


async def test_every_other_route_treats_a_key_as_a_wrong_token(gw: SimpleNamespace) -> None:
    gw.config.auth.rate_limit.enabled = False
    gw.config.rate_limit.enabled = False
    tried = 0
    for route in gw.app.routes:
        if not isinstance(route, Route) or route.path in API_KEY_PATHS:
            continue
        path = route.path.replace(":path", "").replace("{", "").replace("}", "")
        for method in sorted((route.methods or set()) - {"HEAD", "OPTIONS"}):
            wrong = await gw.client.request(method, path, headers=_bearer("wrong"), json={})
            keyed = await gw.client.request(method, path, headers=_bearer(KEY), json={})
            assert keyed.status_code == wrong.status_code, (method, path)
            if path.startswith("/api/") and wrong.status_code == 401:
                tried += 1
    assert tried > 20
    rpc = {"method": "config.get", "params": {}}
    response = await gw.client.post("/api/v1/rpc", json=rpc, headers=_bearer(KEY))
    assert response.status_code == 401


@pytest.mark.parametrize(
    "path",
    [
        "/v1",
        "/v1/",
        "/v1/models/",
        "/v1/models/x",
        "/v1/../api/v1/rpc",
        "//v1/models",
        "/V1/models",
    ],
)
async def test_the_path_is_matched_whole(gw: SimpleNamespace, path: str) -> None:
    response = await gw.client.get(path, headers=_bearer(KEY))
    assert response.status_code == 401


async def test_the_host_header_does_not_choose_the_path(gw: SimpleNamespace) -> None:
    # ``request.url`` is built from Host; the router goes by the request line.
    response = await gw.client.get(
        "/api/sessions", headers={**_bearer(KEY), "host": "127.0.0.1/v1/models?"}
    )
    assert response.status_code in (400, 401, 403), response.status_code


def test_a_key_opens_no_websocket() -> None:
    client = TestClient(create_gateway_app(_config(api_keys=[ENTRY])), client=("127.0.0.1", 50000))
    for token, admitted in ((TOKEN, True), (KEY, False)):
        frames: list[dict[str, Any]] = []
        with client.websocket_connect("/ws", headers={"host": "127.0.0.1"}) as ws:
            ws.receive_json()
            params = {"minProtocol": 3, "maxProtocol": 3, "auth": {"token": token}}
            ws.send_json({"type": "req", "id": "c", "method": "connect", "params": params})
            try:
                frames.append(ws.receive_json())
            except WebSocketDisconnect:
                pass
        assert any(frame.get("type") == "hello-ok" for frame in frames) is admitted


async def test_keys_open_nothing_with_the_endpoints_off(gw: SimpleNamespace) -> None:
    gw.config.gateway.http.chat_completions = False
    assert (await gw.client.get("/v1/models", headers=_bearer(KEY))).status_code == 401


async def test_a_key_is_no_way_round_a_trusted_proxy(gw: SimpleNamespace) -> None:
    gw.config.auth.mode = "trusted-proxy"
    gw.config.auth.trusted_proxy = "10.9.9.9"
    assert (await gw.client.get("/v1/models", headers=_bearer(KEY))).status_code == 401


def test_keys_do_not_make_an_open_gateway_acceptable() -> None:
    from agentos.gateway.config import chat_completions_auth_problem

    config = _config(api_keys=[ENTRY])
    config.auth.mode = "none"
    config.host = "0.0.0.0"
    assert chat_completions_auth_problem(config) is not None


# ── The agents a key is for ──────────────────────────────────────────────────

LIMITED = {**ENTRY, "agents": ["helper"], "rate_limit_per_minute": 5, "own_sessions": True}


def _limit(gw: SimpleNamespace, *agents: str) -> None:
    entries = [{**ENTRY, "agents": list(agents)}, {"name": "other", "key_hash": OTHER_HASH}]
    gw.config.gateway.http = GatewayHttpConfig(chat_completions=True, api_keys=entries)


async def _listed(gw: SimpleNamespace, key: str) -> list[str]:
    response = await gw.client.get("/v1/models", headers=_bearer(key))
    assert response.status_code == 200
    return [model["id"] for model in response.json()["data"]]


async def test_a_limited_key_lists_and_runs_only_its_agents(gw: SimpleNamespace) -> None:
    everything = ["agentos", "agentos/main", "agentos/helper"]
    _limit(gw, "helper")
    assert await _listed(gw, KEY) == ["agentos/helper"]
    body = _body(model="agentos/helper")
    answer = await gw.client.post("/v1/chat/completions", json=body, headers=_bearer(KEY))
    assert answer.status_code == 200, answer.text
    assert gw.model.calls[-1]["session_key"].startswith("agent:helper:")
    # Another key and the gateway token are as before.
    assert await _listed(gw, OTHER_KEY) == await _listed(gw, TOKEN) == everything
    for alias in ("main", "default"):
        _limit(gw, alias)
        assert await _listed(gw, KEY) == ["agentos", "agentos/main"]
        answer = await gw.client.post("/v1/chat/completions", json=_body(), headers=_bearer(KEY))
        assert answer.status_code == 200, answer.text


@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
@pytest.mark.parametrize(
    "model",
    [
        "agentos",
        " agentos ",
        "agentos/main",
        "agentos/default",
        "agentos/main\n",
        "agentos/Main",
        "agentos/helper/../main",
        "agentos/helper,main",
        "agentos/",
        "main",
    ],
)
async def test_another_agent_is_a_model_that_does_not_exist(
    gw: SimpleNamespace, model: str, stream: bool
) -> None:
    _limit(gw, "helper")

    async def ask(name: str, **extra: str) -> httpx.Response:
        return await gw.client.post(
            "/v1/chat/completions",
            json=_body(model=name, stream=stream, user="alice"),
            headers={**_bearer(KEY), **extra},
        )

    refused, missing = await ask(model), await ask("agentos/nobody")
    assert refused.status_code == missing.status_code == 404
    expected = missing.json()
    expected["error"]["message"] = expected["error"]["message"].replace(
        "agentos/nobody", refused.json()["error"]["message"].split("'")[1]
    )
    assert refused.json() == expected and expected["error"]["code"] == "model_not_found"
    # Nor do the other headers tell the two apart.
    extra = {"x-agentos-session-key": "agent:main:openai-x", "x-agentos-model": "no/such"}
    assert (await ask(model, **extra)).json() == refused.json()
    assert gw.model.calls == [] and await gw.storage.list_sessions() == []


async def test_a_limited_key_cannot_continue_another_agents_session(gw: SimpleNamespace) -> None:
    session = {"x-agentos-session-key": "agent:main:openai-notes"}
    made = await gw.client.post("/v1/chat/completions", json=_body(), headers=session)
    assert made.status_code == 200
    _limit(gw, "helper")
    for model, status in (("agentos/helper", 400), ("agentos", 404)):
        response = await gw.client.post(
            "/v1/chat/completions", json=_body(model=model), headers={**_bearer(KEY), **session}
        )
        assert response.status_code == status, response.text
    assert len(gw.model.calls) == 1


async def test_a_key_for_agents_that_are_missing_or_off_opens_none(gw: SimpleNamespace) -> None:
    _limit(gw, "nobody", "off")
    assert await _listed(gw, KEY) == []
    for model in ("agentos", "agentos/nobody", "agentos/off", "agentos/helper"):
        response = await gw.client.post(
            "/v1/chat/completions", json=_body(model=model), headers=_bearer(KEY)
        )
        assert response.status_code == 404


@pytest.mark.parametrize(
    "agents",
    [[], [""], ["*"], ["Helper"], ["agentos/helper"], ["helper\n"], ["a" * 65], "helper", [1]],
    ids=repr,
)
def test_a_bad_agents_list_is_a_config_error(agents: Any) -> None:
    with pytest.raises(ValidationError, match="agents"):
        GatewayHttpConfig(chat_completions=True, api_keys=[{**ENTRY, "agents": agents}])


def test_the_limits_of_a_key_survive_a_config_round_trip() -> None:
    config = _config(api_keys=[LIMITED])
    assert config.to_toml_dict()["gateway"]["http"]["api_keys"] == [LIMITED]
    shown = config.to_public_dict()["gateway"]["http"]["api_keys"]
    assert shown == [{**LIMITED, "key_hash": "[redacted]"}]
    restored, _ = _restore_redacted_values(
        {"gateway": {"http": {"api_keys": shown}}}, config.model_dump()
    )
    assert restored["gateway"]["http"]["api_keys"] == [LIMITED]


# ── The rate of a key ────────────────────────────────────────────────────────


def _rate(gw: SimpleNamespace, limit: int | None, other: int | None = None) -> None:
    entries = [
        {**ENTRY, "rate_limit_per_minute": limit},
        {"name": "other", "key_hash": OTHER_HASH, "rate_limit_per_minute": other},
    ]
    gw.config.gateway.http = GatewayHttpConfig(chat_completions=True, api_keys=entries)


async def _ask(gw: SimpleNamespace, credential: str, **body: Any) -> httpx.Response:
    return await gw.client.post(
        "/v1/chat/completions", json=_body(**body), headers=_bearer(credential)
    )


@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
async def test_a_key_past_its_rate_waits(gw: SimpleNamespace, stream: bool) -> None:
    _rate(gw, 2)
    assert (await _ask(gw, KEY)).status_code == 200
    # Refused for another reason, and counted all the same.
    assert (await _ask(gw, KEY, model="agentos/nobody")).status_code == 404
    refused = await _ask(gw, KEY, stream=stream)
    assert refused.status_code == 429
    error = refused.json()["error"]
    assert (error["type"], error["code"]) == ("rate_limit_error", "rate_limit_exceeded")
    assert 1 <= int(refused.headers["retry-after"]) <= 60
    assert len(gw.model.calls) == 1
    # Listing models is free; another key and the gateway token are not held back.
    assert (await gw.client.get("/v1/models", headers=_bearer(KEY))).status_code == 200
    assert (await _ask(gw, OTHER_KEY)).status_code == 200
    assert (await _ask(gw, TOKEN)).status_code == 200


async def test_a_rate_applies_as_configured_now(gw: SimpleNamespace) -> None:
    _rate(gw, 1, other=1)
    assert [(await _ask(gw, KEY)).status_code for _ in range(2)] == [200, 429]
    assert [(await _ask(gw, OTHER_KEY)).status_code for _ in range(2)] == [200, 429]
    _rate(gw, 2)
    assert [(await _ask(gw, KEY)).status_code for _ in range(2)] == [200, 429]
    _rate(gw, None)
    assert (await _ask(gw, KEY)).status_code == 200


async def test_the_wait_is_rounded_up_and_ends(
    gw: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    guards = HookGuards(clock=lambda: now[0])
    monkeypatch.setattr(HookGuards, "throttled", lambda _self, *a: _throttled(guards, *a))
    _rate(gw, 1)
    assert (await _ask(gw, KEY)).status_code == 200
    now[0] += 57.5
    refused = await _ask(gw, KEY)
    assert (refused.status_code, refused.headers["retry-after"]) == (429, "3")
    now[0] += 3
    assert (await _ask(gw, KEY)).status_code == 200


@pytest.mark.parametrize("limit", [0, -1, 1.5, "many"])
def test_a_bad_rate_is_a_config_error(limit: Any) -> None:
    with pytest.raises(ValidationError, match="rate_limit_per_minute"):
        GatewayHttpConfig(
            chat_completions=True, api_keys=[{**ENTRY, "rate_limit_per_minute": limit}]
        )


# ── The sessions of a key ────────────────────────────────────────────────────


def _own(gw: SimpleNamespace, laptop: bool | None, other: bool | None = None) -> None:
    entries = [
        {**ENTRY, "own_sessions": laptop},
        {"name": "other", "key_hash": OTHER_HASH, "own_sessions": other},
    ]
    gw.config.gateway.http = GatewayHttpConfig(chat_completions=True, api_keys=entries)


async def _in_session(gw: SimpleNamespace, credential: str, name: str) -> httpx.Response:
    headers = {**_bearer(credential), "x-agentos-session-key": f"agent:main:openai-{name}"}
    return await gw.client.post("/v1/chat/completions", json=_body(), headers=headers)


@pytest.mark.parametrize("off", [None, False])
async def test_keys_share_their_sessions_by_default(gw: SimpleNamespace, off: bool | None) -> None:
    _own(gw, off, off)
    for credential in (KEY, OTHER_KEY, TOKEN):
        assert (await _in_session(gw, credential, "notes")).status_code == 200
        assert (await _ask(gw, credential, user="alice")).status_code == 200
    assert len({call["session_key"] for call in gw.model.calls}) == 2
    node = await gw.storage.get_session("agent:main:openai-notes")
    assert node is not None and node.origin == {"kind": "openai"}


async def test_a_key_kept_to_its_own_sessions_continues_only_those(gw: SimpleNamespace) -> None:
    # One made with this very key before the setting was on does not say so.
    for credential, name in ((TOKEN, "token"), (OTHER_KEY, "other"), (KEY, "before")):
        assert (await _in_session(gw, credential, name)).status_code == 200
    _own(gw, True)
    calls = len(gw.model.calls)
    for name in ("token", "other", "before"):
        refused = await _in_session(gw, KEY, name)
        assert refused.status_code == 400
        assert refused.json()["error"]["code"] == "invalid_session_key"
    assert len(gw.model.calls) == calls

    for _ in range(2):
        assert (await _in_session(gw, KEY, "mine")).status_code == 200
    # The setting is this key's: callers without it reach what they did before.
    for credential in (TOKEN, OTHER_KEY):
        assert (await _in_session(gw, credential, "mine")).status_code == 200
    _own(gw, True, True)
    assert (await _in_session(gw, OTHER_KEY, "mine")).status_code == 400


async def test_the_same_user_from_another_client_is_another_session(gw: SimpleNamespace) -> None:
    _own(gw, True, True)
    keys = {}
    for credential in (KEY, OTHER_KEY, TOKEN):
        answers = [await _ask(gw, credential, user="alice") for _ in range(2)]
        assert [answer.status_code for answer in answers] == [200, 200]
        [keys[credential]] = {answer.headers["x-agentos-session-key"] for answer in answers}
    assert len(set(keys.values())) == 3
    # The echoed key goes back in the header, for the client it was given to.
    for credential, status in ((KEY, 200), (OTHER_KEY, 400)):
        name = keys[KEY].removeprefix("agent:main:openai-")
        assert (await _in_session(gw, credential, name)).status_code == status


async def test_two_clients_naming_a_new_session_at_once_do_not_share_it(
    gw: SimpleNamespace,
) -> None:
    _own(gw, True, True)
    answers = await asyncio.gather(
        *(_in_session(gw, credential, "new") for credential in (KEY, OTHER_KEY))
    )
    assert sorted(answer.status_code for answer in answers) == [200, 400]
    assert len(gw.model.calls) == 1


async def test_a_throwaway_session_of_such_a_key_is_deleted_and_swept(
    gw: SimpleNamespace,
) -> None:
    _own(gw, True)
    origins = []
    create = gw.manager.get_or_create

    async def created(**kwargs: Any) -> Any:
        origins.append(kwargs["origin"])
        return await create(**kwargs)

    gw.manager.get_or_create = created
    assert (await _ask(gw, KEY)).status_code == 200
    # The mark the startup sweep looks for.
    assert origins[0] == {"kind": "openai"}
    assert await gw.storage.list_sessions() == []


@pytest.mark.parametrize(
    "origin", [None, {}, {"kind": "acp"}, {"kind": "openai", "x": 1}, {"api_key": "laptop"}]
)
def test_a_session_made_elsewhere_is_nobodys_to_continue(origin: Any) -> None:
    assert not may_continue_session(origin, None)
    assert not may_continue_session(origin, "laptop")


# ── Lockout ──────────────────────────────────────────────────────────────────


async def _from(gw: SimpleNamespace, peer: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=gw.app, client=(peer, 50000))
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1")


async def test_wrong_keys_are_locked_out_like_wrong_tokens(gw: SimpleNamespace) -> None:
    gw.config.auth.rate_limit.max_failures = 3
    async with await _from(gw, "203.0.113.7") as client:
        for _ in range(3):
            response = await client.get("/v1/models", headers=_bearer("aosk_wrong"))
            assert response.status_code == 401
        locked = await client.get("/v1/models", headers=_bearer(KEY))
        assert locked.status_code == 429 and "retry-after" in locked.headers


async def test_a_working_key_does_not_reset_the_count(gw: SimpleNamespace) -> None:
    # Else its holder could guess at the gateway token for ever.
    gw.config.auth.rate_limit.max_failures = 3
    async with await _from(gw, "203.0.113.8") as client:
        for _ in range(3):
            assert (await client.get("/v1/models", headers=_bearer(KEY))).status_code == 200
            guess = await client.get("/api/sessions", headers=_bearer("guess"))
            assert guess.status_code == 401
        assert (await client.get("/v1/models", headers=_bearer(KEY))).status_code == 429
    limiter = gw.app.state.auth_guard.limiter
    assert not limiter.check("203.0.113.8", TOKEN_SCOPE).allowed


# ── Config ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "entries",
    [
        [{"name": "a", "key_hash": KEY}],
        [{"name": "a", "key_hash": KEY_HASH.removeprefix("sha256:")}],
        [{"name": "a", "key_hash": KEY_HASH + "\n"}],
        [{"name": "a", "key_hash": ""}],
        [{"name": "a"}],
        [{"key_hash": KEY_HASH}],
        [{"name": "a", "key": KEY}],
        [{**ENTRY, "agents": [KEY]}],
        [{**ENTRY, "agents": KEY}],
        [{**ENTRY, "agents": [{"id": KEY}]}],
        [{**ENTRY, "rate_limit_per_minute": KEY}],
        [{**ENTRY, "own_sessions": KEY}],
        [{"name": "a b", "key_hash": KEY_HASH}],
        [{"name": KEY + " ", "key_hash": KEY_HASH}],
        [KEY],
        KEY,
        [ENTRY, {"name": "laptop", "key_hash": OTHER_HASH}],
        [ENTRY, {"name": "again", "key_hash": KEY_HASH}],
    ],
)
def test_a_bad_entry_is_refused_without_quoting_a_key(entries: Any) -> None:
    with pytest.raises(ValidationError) as caught:
        GatewayHttpConfig(chat_completions=True, api_keys=entries)
    assert KEY not in str(caught.value) and KEY[:20] not in str(caught.value)


def test_hashes_are_redacted_in_config_reads_and_survive_a_write_back() -> None:
    config = _config(api_keys=[ENTRY, {"name": "other", "key_hash": OTHER_HASH}])
    public = config.to_public_dict()
    assert KEY_HASH not in json.dumps(public, default=str)
    shown = public["gateway"]["http"]["api_keys"]
    unset = {"agents": None, "rate_limit_per_minute": None, "own_sessions": None}
    assert shown[0] == {"name": "laptop", "key_hash": "[redacted]", **unset}
    # Written back in another order, each name keeps its own hash.
    restored, _ = _restore_redacted_values(
        {"gateway": {"http": {"api_keys": shown[::-1]}}}, config.model_dump()
    )
    assert restored["gateway"]["http"]["api_keys"] == [
        {"name": "other", "key_hash": OTHER_HASH, **unset},
        {**ENTRY, **unset},
    ]


def test_a_config_without_keys_is_written_without_the_field() -> None:
    assert "api_keys" not in _config().to_toml_dict()["gateway"]["http"]
    assert _config(api_keys=[ENTRY]).to_toml_dict()["gateway"]["http"]["api_keys"] == [ENTRY]


async def test_a_reload_adds_and_revokes_a_key_at_once(
    storage: SessionStorage, tmp_path: Path
) -> None:
    path = tmp_path / "agentos.toml"

    def write(entries: list[dict[str, str]]) -> None:
        data = _config().to_toml_dict()
        data["state_dir"] = str(tmp_path / "state")
        data["gateway"]["http"]["api_keys"] = entries
        path.write_text(tomli_w.dumps(data), encoding="utf-8")

    write([])
    running = GatewayConfig.load(path)
    gateway = await _gateway(storage, running)
    ctx = SimpleNamespace(config=running, provider_selector=None)

    async def status() -> int:
        return (await gateway.client.get("/v1/models", headers=_bearer(KEY))).status_code

    try:
        assert await status() == 401
        write([ENTRY])
        # An edit of the file alone is held: the key list is the owner's.
        held = reload_config_from_disk(ctx)
        assert held.held_paths and await status() == 401
        applied = reload_config_from_disk(ctx, include_operator_only=True)
        assert applied.restart_paths == () and await status() == 200
        write([])
        reload_config_from_disk(ctx, include_operator_only=True)
        assert await status() == 401
        assert pending_restart_metadata(running) == (False, [])
    finally:
        await gateway.client.aclose()
        await gateway.runtime.shutdown()


# ── Logs and the CLI ─────────────────────────────────────────────────────────


async def test_no_key_or_hash_is_logged(gw: SimpleNamespace) -> None:
    with capture_logs() as logs:
        await gw.client.post("/v1/chat/completions", json=_body(), headers=_bearer(KEY))
        await gw.client.get("/api/sessions", headers=_bearer(KEY))
    text = json.dumps(logs, default=str)
    assert KEY not in text and KEY_HASH not in text
    assert KEY not in redact_terminal_output(f"curl -H 'Authorization: Bearer {KEY}' and {KEY}")


def test_the_cli_makes_a_key_and_the_entry_that_admits_it() -> None:
    runner = CliRunner()
    made = json.loads(runner.invoke(cli, ["gateway", "api-key", "laptop", "--json"]).stdout)
    assert made["key_hash"] == hash_api_key(made["key"]) and made["key"].startswith("aosk_")

    text = runner.invoke(cli, ["gateway", "api-key", "laptop"]).stdout
    entry = tomllib.loads(text[text.index("[[gateway") :])["gateway"]["http"]["api_keys"][0]
    key = next(word for word in text.split() if word.startswith("aosk_"))
    assert entry == {"name": "laptop", "key_hash": hash_api_key(key)}
    assert key != made["key"]

    limited = ["gateway", "api-key", "laptop", "--agent", "helper", "--agent", "main"]
    text = runner.invoke(cli, limited).stdout
    entry = tomllib.loads(text[text.index("[[gateway") :])["gateway"]["http"]["api_keys"][0]
    assert entry["agents"] == ["helper", "main"]
    assert json.loads(runner.invoke(cli, [*limited, "--json"]).stdout)["agents"] == entry["agents"]
    assert "agents" not in made
    refused = runner.invoke(cli, ["gateway", "api-key", "laptop", "--agent", "A b"])
    assert refused.exit_code == 2 and "--agent" in refused.output and "aosk_" not in refused.output

    text = runner.invoke(cli, ["gateway", "api-key", "laptop", "--own-sessions"]).stdout
    entry = tomllib.loads(text[text.index("[[gateway") :])["gateway"]["http"]["api_keys"][0]
    assert entry["own_sessions"] is True and entry.keys() == {"name", "key_hash", "own_sessions"}

    limited = ["gateway", "api-key", "laptop", "--rate-limit", "10"]
    text = runner.invoke(cli, limited).stdout
    entry = tomllib.loads(text[text.index("[[gateway") :])["gateway"]["http"]["api_keys"][0]
    assert entry["rate_limit_per_minute"] == 10 and "agents" not in entry
    made = json.loads(runner.invoke(cli, [*limited, "--json"]).stdout)
    assert made["rate_limit_per_minute"] == 10
    assert runner.invoke(cli, [*limited[:-1], "0"]).exit_code == 2

    refused = runner.invoke(cli, ["gateway", "api-key", 'a"b'])
    assert refused.exit_code == 2 and "aosk_" not in refused.output
