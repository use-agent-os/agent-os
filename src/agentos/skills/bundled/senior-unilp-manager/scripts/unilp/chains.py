"""Chain registry and environment resolution.

Port of ``chains.mjs``, with the environment layer redesigned: the Node original
climbed four directories to a repo root and loaded ``projects/capu/.env``, which is
meaningless for a skill installed from a wheel. Here the process environment is the
primary source — AgentOS injects skill-declared variables into subprocesses — with an
optional dotenv fallback for running the scripts by hand.

The registry exists so another Uniswap v4 deployment can be added without touching
any other module.
"""

from __future__ import annotations

import os
import urllib.parse
from pathlib import Path

# Env var names this skill declares in its SKILL.md frontmatter. Keep the two in
# sync: `requires.env` there is what puts the skill in "Needs setup".
ENV_RPC_BASE = "RPC_BASE_URL"
ENV_RPC_ROBINHOOD = "RPC_ROBINHOOD_URL"
ENV_SIGNER = "UNIV4_LP_PRIVATE_KEY"

NATIVE = "0x0000000000000000000000000000000000000000"
MULTICALL3 = "0xcA11bde05977b3631167028862bE2a173976CA11"
PERMIT2 = "0x000000000022D473030F116dDEE9F6B43aC78BA3"

_env_loaded = False


def state_root() -> Path:
    """Where this skill keeps state (ratchet mandates, the pool cache).

    ``UNILP_STATE_DIR`` wins, then ``$AGENTOS_HOME/state/unilp``, then
    ``~/.agentos/state/unilp``. Lives here rather than in ``journal.py`` because the
    journal needs ``fcntl`` and the read path must import on Windows too.
    """
    load_env()
    configured = os.environ.get("UNILP_STATE_DIR")
    if configured:
        return Path(configured).expanduser()
    home = os.environ.get("AGENTOS_HOME")
    if home:
        return Path(home).expanduser() / "state" / "unilp"
    return Path.home() / ".agentos" / "state" / "unilp"


#: Set by AgentOS for a command it runs through its signing gate.
_GATED_ENV = "AGENTOS_SKILL_SIGNING_GATED"
#: Set by AgentOS in every child environment it builds.
_KEYS_HELD_ENV = "AGENTOS_SIGNING_KEYS_HELD"


def _never_from_file(name: str) -> bool:
    """A signing key comes from the process environment or nowhere.

    Under AgentOS the key is held back from the agent's shell and handed only to
    a gated command; reading it back out of ``~/.agentos/.env`` here would undo
    that for any script the agent runs. Outside AgentOS, export it.
    """
    upper = name.upper()
    return "PRIVATE_KEY" in upper or upper.endswith(("_KEY", "_SECRET", "_MNEMONIC"))


def load_env() -> None:
    """Load a dotenv file if one is configured, without overriding the environment.

    Anything already in ``os.environ`` wins, so ``RPC_BASE_URL=… python3 lp_read.py``
    always beats a file. Under AgentOS this normally finds nothing and does nothing:
    the gateway has already put the declared variables in the process environment.
    """
    global _env_loaded
    if _env_loaded:
        return
    _env_loaded = True
    if os.environ.get(_GATED_ENV):
        # AgentOS ran this as a gated signing command: the environment is the
        # gateway's own, and a .env in the working directory is something the
        # agent may have written (an RPC endpoint that lies to the simulation).
        return

    candidates = [
        os.environ.get("UNILP_ENV"),
        os.environ.get("AGENTOS_HOME") and str(Path(os.environ["AGENTOS_HOME"]) / ".env"),
        str(Path.home() / ".agentos" / ".env"),
        ".env",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate).expanduser()
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, _, value = line.partition("=")
            name = name.strip()
            if name.startswith("export "):
                name = name[7:].strip()
            if name in os.environ:
                continue  # never override an explicit value
            if _never_from_file(name):
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            os.environ[name] = value
        return


CHAINS: dict[str, dict] = {
    "robinhood": {
        "key": "robinhood",
        "name": "Robinhood Chain",
        "chainId": 4663,
        "rpcEnv": [ENV_RPC_ROBINHOOD],
        "nativeCurrency": {"name": "Ether", "symbol": "ETH", "decimals": 18},
        "explorer": "https://robin.etherscan.io",
        "poolManager": "0x8366a39CC670B4001A1121B8F6A443A643e40951",
        "positionManager": "0x58daec3116aae6D93017bAAea7749052E8a04fA7",
        "stateView": "0xF3334192D15450CdD385c8B70e03f9A6bD9E673b",
        "quoter": "0x8Dc178eFB8111BB0973Dd9d722ebeFF267c98F94",
        "universalRouter": "0x8876789976dEcBfCbBbe364623C63652db8C0904",
        "permit2": PERMIT2,
        "multicall3": MULTICALL3,
        # NOT the canonical 0x1F98431c…F984 — that address holds unrelated bytecode here.
        "v3Factory": "0x1f7d7550B1b028f7571E69A784071F0205FD2EfA",
        "v3FeeTiers": [100, 500, 3000, 10000],
        "wrappedNative": "0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73",
        "knownQuotes": {
            "0x0bd7d308f8e1639fab988df18a8011f41eacad73": "WETH",
            "0x5fc5360d0400a0fd4f2af552add042d716f1d168": "USDG",
            NATIVE: "ETH",
        },
        "geckoNetwork": "robinhood",
        # drpc caps eth_getLogs at 100k blocks here (HTTP 500, JSON-RPC code 22) and
        # the v4 contracts deploy at block ~9070, so a full Initialize scan is ~650
        # sequential requests. Never attempt one implicitly; discovery goes through
        # the labelled Doppler hook instead (launchers.py), and reserves through the
        # tick bitmap.
        "logScan": {"supportsFullRange": False, "chunkBlocks": 100_000, "fromBlock": 9_070},
        # Logs are cheap here and carry per-owner attribution, so prefer them.
        "rangeMode": "ticks",
    },
    "base": {
        "key": "base",
        "name": "Base",
        "chainId": 8453,
        "rpcEnv": [ENV_RPC_BASE, "RPC_URL"],
        "nativeCurrency": {"name": "Ether", "symbol": "ETH", "decimals": 18},
        "explorer": "https://basescan.org",
        "poolManager": "0x498581fF718922c3f8e6A244956aF099B2652b2b",
        "positionManager": "0x7C5f5A4bBd8fD63184577525326123B519429bDc",
        "stateView": "0xA3c0c9b65baD0b08107Aa264b0f3dB444b867A71",
        "quoter": "0x0d5e0F971ED27FBfF6c2837bf31316121532048D",
        "universalRouter": "0x6fF5693b99212Da76ad316178A184AB56D299b43",
        "permit2": PERMIT2,
        "multicall3": MULTICALL3,
        "v3Factory": "0x33128a8fC17869897dcE68Ed026d694621f6FDfD",
        "v3FeeTiers": [100, 500, 3000, 10000],
        "wrappedNative": "0x4200000000000000000000000000000000000006",
        "knownQuotes": {
            "0x4200000000000000000000000000000000000006": "WETH",
            "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913": "USDC",
            NATIVE: "ETH",
        },
        "geckoNetwork": "base",
        # Public Base RPCs cap eth_getLogs ranges hard; always chunk.
        "logScan": {"supportsFullRange": False, "chunkBlocks": 9_000, "fromBlock": 25_350_000},
        # ~24M blocks at 9k a chunk is thousands of sequential requests, so a full
        # ModifyLiquidity scan is not viable. Read reserves from the tick bitmap
        # instead: it loses per-owner attribution but keeps exact totals.
        "rangeMode": "ticks",
    },
}

DEFAULT_CHAIN = "robinhood"


def resolve_chain(key_or_id: str | int | None = None) -> dict:
    wanted = str(key_or_id if key_or_id is not None else DEFAULT_CHAIN).lower()
    if wanted in CHAINS:
        return CHAINS[wanted]
    for chain in CHAINS.values():
        if str(chain["chainId"]) == wanted:
            return chain
    known = ", ".join(CHAINS)
    raise ValueError(f'unknown chain "{key_or_id}". Known: {known} (or their chain ids)')


def _url_host(parsed: urllib.parse.SplitResult) -> str:
    """``scheme://host`` of a URL, for an error message.

    Provider keys live in an RPC URL's path (Alchemy, Infura) or query (dRPC),
    and an error is read by the agent, the model and the transcript: name the
    endpoint by its host, never in full.
    """
    host = parsed.hostname or ""
    if host and parsed.port:
        host = f"{host}:{parsed.port}"
    return f"{parsed.scheme}://{host}" if parsed.scheme else host or "the URL"


#: A part of a URL this short carries no provider key worth hiding, and replacing
#: it would mangle ordinary text (``/v2``, ``/rpc``).
_MIN_SECRET_FRAGMENT = 8


def scrub_rpc_url(text: str, url: str) -> str:
    """*text* with the key of the RPC *url* taken out, for an error message.

    A provider's refusal may repeat the URL, its path or query, or the key alone,
    as configured or percent-decoded. The URL becomes its host; every long path
    segment, query value and user info becomes ``…``. Every long query value
    counts, whatever its name: providers do not agree on what to call a key.
    AgentOS does the same for its own clients (``agentos.trading.chains``), which
    a script that also runs without AgentOS cannot import.
    """
    try:
        parsed = urllib.parse.urlsplit(url)
        text = text.replace(url, _url_host(parsed))
    except ValueError:  # not a URL, or a port that is not a number
        return text.replace(url, "the URL")
    parts = parsed.path.split("/")
    parts += [pair.partition("=")[2] for pair in parsed.query.split("&")]
    parts += [parsed.username or "", parsed.password or ""]
    query = f"?{parsed.query}" if parsed.query else ""
    fragments = {parsed.path + query, parsed.query, *parts, *map(urllib.parse.unquote, parts)}
    # Longest first: a part that starts with another one must go whole.
    for fragment in sorted(fragments, key=len, reverse=True):
        if len(fragment.strip("/")) >= _MIN_SECRET_FRAGMENT:
            text = text.replace(fragment, "…")
    return text


def require_http_url(url: str, label: str) -> str:
    """Return *url* if it is an ``http(s)`` URL with a host, else raise ValueError.

    ``urllib.request.urlopen`` also speaks ``file:``, ``ftp:`` and ``data:``, so
    an unchecked endpoint turns this script into an arbitrary local-file reader:
    ``file:///etc/passwd`` reads the file and hands the contents back to the
    agent. Parsed with ``urlsplit`` rather than a ``startswith`` prefix test, so
    neither ``HTTP://`` casing nor leading whitespace decides the answer.
    """
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError(f"empty {label}")
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except ValueError:
        raise ValueError(f"invalid {label}: not a URL; must be http:// or https://") from None
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(
            f"invalid {label} scheme {parsed.scheme!r} for {_url_host(parsed)}: "
            "must be http:// or https://"
        )
    if not parsed.netloc:
        raise ValueError(f"{label} has no host: must be http:// or https://")
    return cleaned


def resolve_rpc_url(chain: dict, override: str | None = None) -> str:
    if override:
        return require_http_url(override, "--rpc")
    load_env()
    for name in chain["rpcEnv"]:
        value = os.environ.get(name)
        if value:
            return require_http_url(value, name)
    names = " or ".join(chain["rpcEnv"])
    raise RuntimeError(
        f"no RPC url for {chain['name']}. Set {names} in the agent environment "
        f"(AgentOS: Settings > Skills > Set {chain['rpcEnv'][0]}), or pass --rpc <url>"
    )


def resolve_private_key(signer_env: str = ENV_SIGNER) -> str:
    """Read and normalise the signing key.

    Deliberately reads only from the environment and never from argv: a key on a
    command line lands in shell history and in the agent transcript, and AgentOS's
    redaction only masks the ``NAME=value`` shape, not a bare hex string.

    Only the derived address is ever printed; the key itself is never logged.
    """
    load_env()
    raw = os.environ.get(signer_env)
    if not raw and os.environ.get(_KEYS_HELD_ENV):
        raise RuntimeError(
            f"{signer_env} is held back from the agent's shell by AgentOS. It is passed "
            "only to a direct run of this skill's own script: one command, "
            '`python3 "<skill dir>/scripts/<script>.py" <command> ...` (an optional leading '
            'S="<skill dir>/scripts" is fine), with no pipe, redirect, `cd` or second '
            "command. A --broadcast also needs the user's approval, which AgentOS asks "
            "for itself."
        )
    if not raw:
        raise RuntimeError(
            f"env var {signer_env} is not set. Set it in the agent environment "
            f"(AgentOS: Settings > Skills > Set {signer_env}), or pass --signer-env <VAR>"
        )
    key = raw.strip().strip('"').strip("'")
    if not key.startswith("0x"):
        key = "0x" + key
    if len(key) != 66:
        raise RuntimeError(f"{signer_env} is not a 32-byte hex private key")
    # Validate the alphabet here rather than letting int(key, 16) do it downstream.
    # ValueError embeds the offending string in its message, so a key with one
    # mistyped character would be printed in full by the top-level error handler
    # and land in the agent transcript. Never let key material reach an exception.
    if any(character not in "0123456789abcdefABCDEF" for character in key[2:]):
        raise RuntimeError(
            f"{signer_env} is not valid hex (32 bytes, 0-9/a-f). "
            "The value is not shown here on purpose."
        )
    return key


def resolve_signer_address(signer_env: str = ENV_SIGNER) -> str:
    """The wallet address the signing key derives — the answer to "which wallet is mine".

    Imports from ``account`` rather than ``secp256k1`` on purpose. An address is public
    information derived one-way from the key, so answering this question does not need a
    signing path anywhere in reach, and ``lp_read.py`` can therefore call it without
    becoming able to move funds. The distinction is structural: ``account`` has no
    ``sign_digest`` in it.

    The key itself never leaves this function.
    """
    from .account import account_from_private_key

    return account_from_private_key(resolve_private_key(signer_env))["address"]
