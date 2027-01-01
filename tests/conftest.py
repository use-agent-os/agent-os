from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_PYTEST_STATE_ROOT = Path(tempfile.gettempdir()) / f"agentos-pytest-{os.getpid()}"

# Under pytest-xdist every worker is its own process. The pid-based defaults
# below already differ per worker, but CI exports one state/log directory for
# the whole job, and workers sharing it race on the same SQLite files and the
# per-state-dir config approval. Give each worker its own subdirectory.
_XDIST_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")
if _XDIST_WORKER:
    for _name in ("AGENTOS_STATE_DIR", "AGENTOS_LOG_DIR", "AGENTOS_VAULT_KEK_DIR"):
        _preset = os.environ.get(_name)
        if _preset:
            os.environ[_name] = str(Path(_preset) / _XDIST_WORKER)
    # On Linux an xdist worker starts with COLUMNS=80 / LINES=24 already in
    # its environment. Rich reads COLUMNS once, when the shared CLI console in
    # ``agentos.ui`` is built at collection, and then ignores the width a test
    # passes later, so every CLI table renders at 80 columns. A worker has no
    # terminal; tests that need a width set COLUMNS themselves.
    os.environ.pop("COLUMNS", None)
    os.environ.pop("LINES", None)

os.environ.setdefault("AGENTOS_STATE_DIR", str(_PYTEST_STATE_ROOT / "state"))
os.environ.setdefault("AGENTOS_LOG_DIR", str(_PYTEST_STATE_ROOT / "logs"))
# The vault seals unlock.key with a key kept outside the state root, by
# default under the real home; tests must never write there.
os.environ.setdefault("AGENTOS_VAULT_KEK_DIR", str(_PYTEST_STATE_ROOT / "vault-keys"))
os.environ.setdefault("AGENTOS_TURN_CALL_LOG", "0")
# A developer's own key must not reroute the transcription route's tests to
# the AgentOS speech service; tests that want it set it with monkeypatch.
os.environ.pop("AGENTOS_API_KEY", None)
# OpenCAP, Surplus and OpenRouter price lookups refresh their catalogs over the
# network when the cache is cold. Default tests must stay offline; tests that
# exercise the refresh opt back in with monkeypatch.setenv. OpenRouter's
# fallback endpoint for a model with no owner endpoint moves between runs, and
# the cost-aware router reads these prices, so a live lookup made tier choice
# depend on whichever reseller OpenRouter happened to list first.
os.environ.setdefault("AGENTOS_OPENCAP_LIVE_PRICING", "0")
os.environ.setdefault("AGENTOS_SURPLUS_LIVE_PRICING", "0")
os.environ.setdefault("AGENTOS_OPENROUTER_LIVE_PRICING", "0")
# Every dispatched RPC call is checked against its method's wire contract
# (``agentos.gateway.contract``): a params or result mismatch fails the call
# with CONTRACT_VIOLATION, so the existing dispatch tests prove the specs.
os.environ.setdefault("AGENTOS_RPC_CONTRACT", "strict")
# One connect slower than this (1 s by default) moves the whole process to the
# sqlite3 fallback. On a busy CI runner that made later tests in the same worker
# run on a backend they are not about; the tests of the fallback ask for it.
os.environ.setdefault("AGENTOS_AIOSQLITE_CONNECT_TIMEOUT_SEC", "30")


import pytest  # noqa: E402

# CI splits the suite with --shard=I/N; see tests/ci_shard.py.
from ci_shard import (  # noqa: E402, F401
    pytest_addoption,
    pytest_collection_modifyitems,
    pytest_configure,
    pytest_sessionfinish,
    pytest_testnodedown,
)
from repository_guard import on_this_machine  # noqa: E402

#: The test :func:`_no_unregistered_events` last saw start.
_last_test_nodeid: str | None = None


@pytest.fixture(autouse=True)
def _no_unregistered_events(request: pytest.FixtureRequest):
    """Fail a test whose code sent an event the registry does not know.

    Under strict the send path raises, but a broadcast swallows the error and
    goes on, so the refused names are collected and checked here. Fix it by
    registering the name in ``agentos/gateway/contract/events.py``.

    A name refused between two tests (a background task an earlier test left
    running) fails the next test, naming the test that ran before it.
    """
    global _last_test_nodeid
    events = sys.modules.get("agentos.gateway.contract.events")
    leftover = events.take_rejected() if events is not None else []
    previous, _last_test_nodeid = _last_test_nodeid, request.node.nodeid
    if leftover:
        pytest.fail(
            f"unregistered gateway events {sorted(set(leftover))} were sent after "
            f"{previous} ended (a task it left running?): add them to FIXED_EVENTS "
            "in src/agentos/gateway/contract/events.py",
            pytrace=False,
        )
    yield
    events = sys.modules.get("agentos.gateway.contract.events")
    rejected = events.take_rejected() if events is not None else []
    if rejected:
        pytest.fail(
            f"sent unregistered gateway events {sorted(set(rejected))}: add them to "
            "FIXED_EVENTS in src/agentos/gateway/contract/events.py",
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def _no_remote_repository():
    """Fail a test whose code asks a git repository that is not on this machine.

    ``agentos.work.repository`` is told where its repository is. A test that does not
    say so gets github.com. That is refused before git starts. The code under test
    may take the error for an ordinary failure, so what was asked for is kept, given
    to the test, and checked at its end.
    """
    from agentos.work.repository import Repository

    asked: list[str] = []
    real = Repository._call

    async def _call(self, *args, **how):
        if how.get("network") and not on_this_machine(self._address):
            asked.append(self._address)
            raise RuntimeError("a test asked a repository that is not on this machine")
        return await real(self, *args, **how)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Repository, "_call", _call)
        yield asked
    if asked:
        pytest.fail(
            f"asked {sorted(set(asked))} for a git repository: give the code one with an "
            "address that starts with file://",
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def _reset_redaction_secret_registry():
    """Keep the process-global secret-value registry (WAL-09) from leaking.

    A vault or env test that registers a password/key would otherwise mask that
    literal in an unrelated test's output (e.g. the trading password
    ``correct horse battery`` masking a passphrase-redaction assertion).
    """
    from agentos.redact import clear_registered_secret_values

    clear_registered_secret_values()
    yield
    clear_registered_secret_values()


@pytest.fixture(autouse=True)
def _reset_held_completion_notices():
    """Keep completion notices held for a running turn from outliving their test.

    ``gateway.subagent_announce`` keeps them, and the tasks that send them, in
    module globals. A test that ends with its event loop closed under such a
    task would leave both behind for every later test in the process. Only a
    module some test already imported can hold any.
    """
    announce = sys.modules.get("agentos.gateway.subagent_announce")
    if announce is not None:
        announce.reset_held_notices()
    yield
    announce = sys.modules.get("agentos.gateway.subagent_announce")
    if announce is not None:
        announce.reset_held_notices()


@pytest.fixture(autouse=True)
def _restore_process_globals(monkeypatch: pytest.MonkeyPatch):
    """Undo process-wide state that production entry points set and never reset.

    Gateway boot calls ``structlog.configure`` (DEBUG filtering, spliced
    processors), registers the channel manager for the ``cron`` tool and
    installs the outbox of subagent wakes; the ACP command configures structlog
    at WARNING. A test that runs one of those leaks it into every later test in
    the same process, so ``capture_logs`` sees no INFO lines, cron validation
    sees a stranger's channels and a subagent completion is written to a closed
    database. Which tests come later depends on how pytest-xdist schedules them.
    """
    import structlog

    from agentos.sandbox import sensitive_paths

    # Paths a gateway puts on the floor. ``execute_code`` hands them all to the
    # program it starts, and enough of them no longer fit a Windows command line.
    floors = (sensitive_paths._protected_config_paths, sensitive_paths._protected_secret_paths)
    kept_floors = [set(paths) for paths in floors]
    config = structlog.get_config()
    config["processors"] = list(config["processors"])

    control = sys.modules.get("agentos.tools.builtin.control")
    if control is not None:
        monkeypatch.setattr(control, "_channel_manager_ref", control._channel_manager_ref)

    yield
    for paths, kept in zip(floors, kept_floors, strict=True):
        paths.intersection_update(kept)

    structlog.configure(**config)
    wakes = sys.modules.get("agentos.gateway.subagent_wakes")
    if wakes is not None:
        wakes.set_wake_outbox(None)


@pytest.fixture(autouse=True)
def _fresh_config_approval():
    """Each test starts with no operator config approval on file.

    The state directory is shared by the whole run, and the approval
    (``gateway.config_approval``) is per state directory: a gateway booted by
    one test would otherwise hold the config of the next test's gateway.
    """
    from agentos.gateway.config_approval import approval_path

    target = approval_path()
    target.unlink(missing_ok=True)
    yield
    target.unlink(missing_ok=True)
