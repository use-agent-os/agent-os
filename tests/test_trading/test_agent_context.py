"""The desk follows the live vault without filing chats into a project."""

import html
import json
from types import SimpleNamespace

import pytest

from agentos.engine.runtime import TurnRunner
from agentos.gateway.boot import build_turn_runner_from_services
from tests.test_trading.conftest import PASSWORD


@pytest.mark.asyncio
async def test_wallet_snapshot_follows_primary_removal_and_repopulation(service):
    vault = service.vault
    assert json.loads(service.agent_context())["wallets"] == []
    vault.setup(PASSWORD, "auto")
    a = vault.create("A")
    b = vault.create("B")
    assert json.loads(service.agent_context())["primaryWallet"] == a.address
    vault.set_primary(b.address)
    service.config.daily_cap_usd = 250
    current = json.loads(service.agent_context())
    assert current["primaryWallet"] == b.address
    assert current["dailyCapUsd"] == 250
    assert current["chains"]
    assert current["approvalThresholdUsd"] == service.config.approval_threshold_usd
    assert current["wallets"] == [{"label": w.label, "address": w.address} for w in (a, b)]
    await service.remove_wallet(b.address, PASSWORD)
    assert json.loads(service.agent_context())["primaryWallet"] == a.address
    assert b.address not in service.agent_context()
    await service.remove_wallet(a.address, PASSWORD)
    empty = json.loads(service.agent_context())
    assert empty["primaryWallet"] is None and empty["wallets"] == []
    c = vault.create("C")
    assert json.loads(service.agent_context())["primaryWallet"] == c.address


@pytest.mark.asyncio
async def test_context_is_isolated_and_read_failure_does_not_reuse_wallets():
    calls = []

    def unavailable():
        calls.append(True)
        raise RuntimeError("internal detail")

    runner = TurnRunner(provider_selector=None, trading_context=unavailable)
    assert await runner._trading_context_block("main") is None
    assert calls == []
    text = await runner._trading_context_block("trading")
    assert "unavailable" in text and "internal detail" not in text


@pytest.mark.asyncio
async def test_gateway_runner_tracks_live_wallets_without_a_desktop(service, gateway_config):
    runner = build_turn_runner_from_services(
        SimpleNamespace(
            config=gateway_config,
            provider_selector=None,
            tool_registry=None,
            session_manager=None,
            skill_loader=None,
            usage_tracker=None,
        )
    )
    service.vault.setup(PASSWORD, "auto")
    wallet = service.vault.create("Desk")
    assert wallet.address in await runner._trading_context_block("trading")
    assert await runner._trading_context_block("main") is None
    await service.remove_wallet(wallet.address, PASSWORD)
    updated = await runner._trading_context_block("trading")
    assert wallet.address not in updated
    assert '"wallets": []' in html.unescape(updated)
