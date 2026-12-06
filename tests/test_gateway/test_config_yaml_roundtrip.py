"""The console's YAML mode writes a config as text (``objToYaml`` in
``frontend/src/views/config/logic.ts``); the gateway reads that text back.

``tests/fixtures/config_yaml/cases.json`` holds, for each case, a value and
the text the console writes for it. The console's own test
(``logic.test.ts``) holds the writer to that text; this file holds the
gateway's reader to the value. Together: what the console shows in YAML mode
is, read back, the config it was shown.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

import agentos.gateway.rpc_config  # noqa: F401  ensures config.* registration
from agentos.gateway.config import AuthConfig, GatewayConfig
from agentos.gateway.config_persist import set_runtime_overrides
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc_config import _parse_config_text, diff_paths

_CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "config_yaml" / "cases.json").read_text("utf-8")
)["cases"]
_BY_NAME = {case["name"]: case for case in _CASES}


def _same(a: Any, b: Any) -> bool:
    """Equal, and of the same kind: ``1``, ``1.0`` and ``True`` are three values.

    A whole float and the int it equals are let through as one: JSON does not
    tell ``60.0`` from ``60``, so the console never could.
    """
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return list(a) == list(b) and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    return bool(a == b)


def test_same_tells_kinds_apart() -> None:
    assert _same({"a": [1, "x", None, True]}, {"a": [1, "x", None, True]})
    assert _same(60, 60.0)
    for a, b in [(1, True), ("1", 1), (None, "null"), ("yes", True), (None, ""), ([], {})]:
        assert not _same(a, b), (a, b)
        assert not _same({"k": a}, {"k": b})


def test_the_fixture_is_filled() -> None:
    assert len(_CASES) > 5
    assert all(isinstance(case["yaml"], str) for case in _CASES)
    assert any("[redacted]" in case["yaml"] for case in _CASES)


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_the_gateway_reads_back_what_the_console_wrote(case: dict[str, Any]) -> None:
    read = _parse_config_text({"config_yaml": case["yaml"]}, "config_yaml")
    assert _same(read, case["value"]), _first_difference(read, case["value"])
    # And so does plain YAML 1.1, which the console's text does not lean on
    # the bounded reader to be read by.
    plain = yaml.safe_load(case["yaml"])
    assert _same(plain if plain is not None else {}, case["value"])


def _first_difference(read: Any, wanted: Any, at: str = "") -> str:
    if isinstance(read, dict) and isinstance(wanted, dict):
        if list(read) != list(wanted):
            return f"{at}: keys {list(read)!r} != {list(wanted)!r}"
        for key in read:
            if not _same(read[key], wanted[key]):
                return _first_difference(read[key], wanted[key], f"{at}.{key}")
    if isinstance(read, list) and isinstance(wanted, list) and len(read) == len(wanted):
        for i, (x, y) in enumerate(zip(read, wanted, strict=True)):
            if not _same(x, y):
                return _first_difference(x, y, f"{at}[{i}]")
    return f"{at}: read {read!r}, wanted {wanted!r}"


# --- config.apply, with the console's own text ------------------------------


@pytest.fixture
def _no_overrides():
    set_runtime_overrides(None)
    yield
    set_runtime_overrides(None)


def _running(tmp_path: Path) -> tuple[GatewayConfig, Path]:
    """A gateway whose config is the fixture's ``config`` case, secrets real."""
    import tomli_w

    shown = _BY_NAME["config"]["value"]
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "config.toml"
    on_disk = {
        "auth": {"mode": "token", "token": "the-real-token"},
        "llm": {"model": shown["llm"]["model"], "api_key": "the-real-key"},
    }
    with open(path, "wb") as f:
        tomli_w.dump(on_disk, f)
    config = GatewayConfig(
        config_path=str(path),
        auth=AuthConfig(mode="token", token="the-real-token"),
        llm={**shown["llm"], "api_key": "the-real-key"},
    )
    return config, path


def _disk(path: Path) -> dict[str, Any]:
    with open(path, "rb") as f:
        return tomllib.load(f)


async def _apply(tmp_path: Path, text: str, baseline: str) -> tuple[dict[str, Any], RpcContext]:
    """Apply ``text`` over ``baseline`` on a fresh gateway; its file after, and its context."""
    config, path = _running(tmp_path)
    ctx = RpcContext(conn_id="t", config=config)
    res = await get_dispatcher().dispatch(
        "r1", "config.apply", {"config_yaml": text, "baseline_yaml": baseline}, ctx
    )
    assert res.error is None, res.error
    return _disk(path), ctx


@pytest.mark.asyncio
async def test_config_apply_takes_the_untouched_text_and_changes_nothing(
    tmp_path: Path, _no_overrides: None
) -> None:
    text = _BY_NAME["config"]["yaml"]
    running = _running(tmp_path / "ref")[0].model_dump(mode="python", exclude={"config_path"})
    saved, ctx = await _apply(tmp_path / "a", text, text)
    assert ctx.config is not None
    assert ctx.config.model_dump(mode="python", exclude={"config_path"}) == running
    # The redacted secrets came through whole and were put back, not saved.
    assert saved["auth"]["token"] == "the-real-token"
    assert saved["llm"]["api_key"] == "the-real-key"
    assert saved["llm"]["model"] == "anthropic/claude-haiku-5.5"


@pytest.mark.asyncio
async def test_config_apply_changes_the_one_nested_value_that_was_edited(
    tmp_path: Path, _no_overrides: None
) -> None:
    baseline = _BY_NAME["config"]["yaml"]
    line = "  model: anthropic/claude-haiku-5.5"
    assert baseline.count(line) == 1
    edited = baseline.replace(line, "  model: another/model")
    # As the gateway reads the two texts, one path differs.
    assert diff_paths(
        _parse_config_text({"t": baseline}, "t"), _parse_config_text({"t": edited}, "t")
    ) == {"llm.model"}

    untouched, _ = await _apply(tmp_path / "a", baseline, baseline)
    saved, _ = await _apply(tmp_path / "b", edited, baseline)
    assert saved["llm"]["model"] == "another/model"
    assert untouched["llm"]["model"] == "anthropic/claude-haiku-5.5"
    # Nothing else in the file differs from a save that edited nothing.
    saved["llm"]["model"] = untouched["llm"]["model"]
    saved.pop("config_path", None)
    untouched.pop("config_path", None)
    assert saved == untouched
