"""``config.parse`` reads config YAML for a console that signs its writes, and
a signed ``config.apply`` carries settings, never YAML text."""

from __future__ import annotations

import time
from dataclasses import replace

import pytest

from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc.device_classes import DEVICE_METHOD_CLASSES
from agentos.gateway.rpc_config import _handle_config_apply, _handle_config_parse

DEVICES_OFF = 'auth:\n  mode: token\n  devices:\n    mode: "off"\n'


def _ctx() -> RpcContext:
    return RpcContext(conn_id="t", config=GatewayConfig())


@pytest.mark.asyncio
async def test_it_reads_the_text_as_config_apply_would() -> None:
    out = await _handle_config_parse(
        {"config_yaml": DEVICES_OFF, "baseline_yaml": "auth:\n  mode: token\n"}, _ctx()
    )
    assert out == {
        "config": {"auth": {"mode": "token", "devices": {"mode": "off"}}},
        "baseline": {"auth": {"mode": "token"}},
    }
    # YAML 1.1, the reader config.apply uses: a bare `off` is false, not "off".
    bare = await _handle_config_parse({"config_yaml": "a:\n  mode: off\n"}, _ctx())
    assert bare == {"config": {"a": {"mode": False}}}
    assert await _handle_config_parse({"config_yaml": ""}, _ctx()) == {"config": {}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "- a\n- b\n",  # not a mapping
        "a: [1, 2\n",  # not YAML
        "on: 1\n",  # the key True
        "1: x\n",  # the key 1
        "a: 2026-01-01\n",  # a date
        "a: !!set {x, y}\n",  # a set
        "a: .inf\n",
        "a: .nan\n",
        "a: !!python/object/apply:os.system ['true']\n",
    ],
)
async def test_it_hands_over_nothing_json_would_change(text: str) -> None:
    with pytest.raises(ValueError):
        await _handle_config_parse({"config_yaml": text}, _ctx())


@pytest.mark.asyncio
async def test_it_wants_text_of_a_sane_length() -> None:
    for params in (None, {}, {"config_yaml": 1}, {"config_yaml": "a: 1", "baseline_yaml": None}):
        with pytest.raises(ValueError):
            await _handle_config_parse(params, _ctx())
    with pytest.raises(ValueError, match="too long"):
        await _handle_config_parse({"config_yaml": "#" * 262_145}, _ctx())


@pytest.mark.asyncio
async def test_it_changes_nothing_and_is_a_plain_read_for_a_device() -> None:
    ctx = _ctx()
    before = ctx.config.model_dump()
    res = await get_dispatcher().dispatch("r1", "config.parse", {"config_yaml": DEVICES_OFF}, ctx)
    assert res.ok, res.error
    assert ctx.config.model_dump() == before
    for via in ("device", "device_session"):
        assert DEVICE_METHOD_CLASSES[via]["config.parse"] == "session"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"config_yaml": DEVICES_OFF},
        {"config_yaml": DEVICES_OFF, "baseline_yaml": "auth:\n  mode: token\n"},
        # Beside a config object too: nothing unread rides along.
        {"config": {}, "baseline_yaml": "a: 1\n"},
        {"config": {}, "config_yaml": DEVICES_OFF},
    ],
)
async def test_a_signed_apply_carries_no_yaml_text(params: dict) -> None:
    ctx = replace(_ctx(), signed=object())
    before = ctx.config.model_dump()
    with pytest.raises(ValueError, match="not YAML text"):
        await _handle_config_apply(params, ctx)
    assert ctx.config.model_dump() == before


def test_a_browser_signs_the_apply_it_sends() -> None:
    assert DEVICE_METHOD_CLASSES["device_session"]["config.apply"] == "signed"
    assert DEVICE_METHOD_CLASSES["device_session"]["config.patch"] == "signed"


def _bomb(levels: int) -> str:
    lines = ["a0: &a0 [" + ", ".join(['"lol"'] * 9) + "]"]
    for n in range(1, levels):
        lines.append(f"a{n}: &a{n} [" + ", ".join([f"*a{n - 1}"] * 9) + "]")
    return "\n".join(lines) + "\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("levels", [7, 9, 12])
async def test_a_few_hundred_characters_of_aliases_are_refused_at_once(levels: int) -> None:
    started = time.monotonic()
    with pytest.raises(ValueError, match="aliases are not read"):
        await _handle_config_parse({"config_yaml": _bomb(levels)}, _ctx())
    assert time.monotonic() - started < 2
    with pytest.raises(ValueError, match="aliases are not read"):
        await _handle_config_parse(
            {"config_yaml": "a: 1\n", "baseline_yaml": _bomb(levels)}, _ctx()
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "a: &a [*a]\n",  # a list that holds itself
        "a: &a {b: *a}\n",
        "a: " + "[" * 5000 + "]" * 5000 + "\n",
        "a: " + "[" * 80 + "]" * 80 + "\n",
    ],
)
async def test_a_document_without_a_bottom_is_refused_as_one(text: str) -> None:
    with pytest.raises(ValueError):
        await _handle_config_parse({"config_yaml": text}, _ctx())


@pytest.mark.asyncio
async def test_a_config_of_ordinary_size_still_reads() -> None:
    whole = GatewayConfig().model_dump(mode="json")
    import yaml

    out = await _handle_config_parse({"config_yaml": yaml.safe_dump(whole)}, _ctx())
    assert out == {"config": whole}
    big = "\n".join(f"k{i}: {i}" for i in range(20_000)) + "\n"
    assert len((await _handle_config_parse({"config_yaml": big}, _ctx()))["config"]) == 20_000


@pytest.mark.asyncio
async def test_a_whole_number_a_console_would_round_is_refused() -> None:
    edge = 2**53 - 1
    out = await _handle_config_parse({"config_yaml": f"a: {edge}\nb: -{edge}\n"}, _ctx())
    assert out == {"config": {"a": edge, "b": -edge}}
    for text in (f"a: {edge + 1}\n", f"a: -{edge + 1}\n", "a: 123456789012345678901234567890\n"):
        with pytest.raises(ValueError, match="must be quoted"):
            await _handle_config_parse({"config_yaml": text}, _ctx())
    quoted = await _handle_config_parse(
        {"config_yaml": 'a: "123456789012345678901234567890"\n'}, _ctx()
    )
    assert quoted == {"config": {"a": "123456789012345678901234567890"}}


def _merge_bomb(levels: int) -> str:
    lines = ["a0: &a0 {k: 1}"]
    for n in range(1, levels):
        lines += [f"a{n}: &a{n}", "  <<: [" + ", ".join([f"*a{n - 1}"] * 9) + "]", f"  k{n}: 1"]
    return "\n".join(lines) + "\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("levels", [8, 12])
async def test_merge_keys_cannot_expand_inside_the_reader(levels: int) -> None:
    started = time.monotonic()
    with pytest.raises(ValueError, match="aliases are not read"):
        await _handle_config_parse({"config_yaml": _merge_bomb(levels)}, _ctx())
    assert time.monotonic() - started < 2


@pytest.mark.asyncio
async def test_no_alias_is_read_and_the_answer_is_no_longer_than_its_text() -> None:
    import json

    long = 'a: &a "' + "x" * 100_000 + '"\nb: [' + ", ".join(["*a"] * 200) + "]\n"
    for text in (long, "base: &b {x: 1}\none: *b\n", "a: &a 1\nb: *a\n"):
        with pytest.raises(ValueError, match="write the value out"):
            await _handle_config_parse({"config_yaml": text}, _ctx())
    # An anchor nobody uses, and a merge written out in place, name nothing more.
    out = await _handle_config_parse({"config_yaml": "a: &a {x: 1}\nb:\n  <<: {y: 2}\n"}, _ctx())
    assert out == {"config": {"a": {"x": 1}, "b": {"y": 2}}}
    for text in (
        "\n".join(f"k{i}: {i}" for i in range(20_000)) + "\n",
        "a: [" + ",".join(["0"] * 40_000) + "]\n",
        "a: " + "x" * 200_000 + "\n",
        "a: " + "{b: " * 60 + "1" + "}" * 60 + "\n",
    ):
        out = await _handle_config_parse({"config_yaml": text}, _ctx())
        assert len(json.dumps(out)) < 3 * len(text) + 64
