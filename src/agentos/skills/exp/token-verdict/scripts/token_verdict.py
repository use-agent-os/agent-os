#!/usr/bin/env python3
"""Query Edge Signals Token Verdict for an EVM token contract grade.

GET https://signals.edge.report/v1/token-verdict?token=0x...&chain=base

On HTTP 200, prints the verdict JSON to stdout and exits 0.
On HTTP 402, prints payment-required details (body + headers) to stdout and
exits 2. The script does not implement x402 payment — only forwards X-PAYMENT
when the user supplies it via --payment-header or TOKEN_VERDICT_PAYMENT.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve()
_SRC_ROOT = _HERE.parents[5] if len(_HERE.parents) > 5 else None
if (
    _SRC_ROOT is not None
    and (_SRC_ROOT / "agentos" / "skill_stdio.py").is_file()
    and str(_SRC_ROOT) not in sys.path
):
    sys.path.insert(0, str(_SRC_ROOT))
from agentos.skill_stdio import configure_utf8_stdio, write_stdout  # noqa: E402

BASE_URL = "https://signals.edge.report/v1/token-verdict"
USER_AGENT = "agentos-token-verdict-skill/1.0 (+https://github.com/use-agent-os/agent-os)"

SUPPORTED_CHAINS = frozenset({"base", "ethereum", "bsc", "arbitrum", "optimism", "polygon"})
TOKEN_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PAYMENT_REQUIRED = 2

PAYMENT_HEADER_NAMES = (
    "PAYMENT-REQUIRED",
    "X-PAYMENT-REQUIRED",
    "payment-required",
    "x-payment-required",
)


def normalize_token(raw: str) -> str | None:
    value = raw.strip()
    if not TOKEN_RE.fullmatch(value):
        print(
            "token must be an EVM address: 0x followed by exactly 40 hexadecimal digits",
            file=sys.stderr,
        )
        return None
    return value


def normalize_chain(raw: str) -> str | None:
    chain = raw.strip().lower()
    if chain not in SUPPORTED_CHAINS:
        supported = ", ".join(sorted(SUPPORTED_CHAINS))
        print(f"unsupported chain {raw!r}; supported: {supported}", file=sys.stderr)
        return None
    return chain


def resolve_payment_header(args: argparse.Namespace) -> str | None:
    from_flag = (getattr(args, "payment_header", None) or "").strip()
    if from_flag:
        return from_flag
    from_env = os.environ.get("TOKEN_VERDICT_PAYMENT", "").strip()
    return from_env or None


def build_url(token: str, chain: str) -> str:
    query = urllib.parse.urlencode({"token": token, "chain": chain})
    return f"{BASE_URL}?{query}"


def extract_payment_headers(resp: Any) -> dict[str, str]:
    found: dict[str, str] = {}
    headers = getattr(resp, "headers", None) or getattr(resp, "hdrs", None)
    if headers is None:
        return found
    for name in PAYMENT_HEADER_NAMES:
        value = headers.get(name)
        if value:
            found[name] = value
    return found


def fetch_verdict(
    token: str,
    chain: str,
    *,
    payment_header: str | None,
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if payment_header:
        headers["X-PAYMENT"] = payment_header

    req = urllib.request.Request(build_url(token, chain), headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
            payment_headers = extract_payment_headers(resp)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        status = exc.code
        payment_headers = extract_payment_headers(exc)
    except urllib.error.URLError as exc:
        print(f"network error: {exc.reason}", file=sys.stderr)
        return EXIT_ERROR, {"ok": False, "error": f"network: {exc.reason}"}

    try:
        body: Any = json.loads(raw)
    except json.JSONDecodeError:
        body = {"raw": raw[:4000]}

    if status == 200:
        if isinstance(body, dict):
            payload = dict(body)
        else:
            payload = {"verdict": body}
        payload["ok"] = True
        payload["status"] = status
        return EXIT_OK, payload

    if status == 402:
        unpaid: dict[str, Any] = {
            "ok": False,
            "status": status,
            "payment_required": True,
            "body": body,
            "payment_headers": payment_headers,
            "note": (
                "HTTP 402 — payment required ($0.01 USDC on Base via x402). "
                "This script does not pay. Retry with --payment-header or "
                "TOKEN_VERDICT_PAYMENT only if the human explicitly agrees."
            ),
        }
        return EXIT_PAYMENT_REQUIRED, unpaid

    message = raw.strip()[:500] if isinstance(raw, str) else str(body)
    print(f"HTTP {status}: {message}", file=sys.stderr)
    return EXIT_ERROR, {"ok": False, "status": status, "body": body}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="token_verdict.py",
        description="Query Edge Signals token verdict (contract / honeypot grade).",
    )
    parser.add_argument(
        "token_pos",
        nargs="?",
        help="EVM token contract address (0x + 40 hex)",
    )
    parser.add_argument(
        "--token",
        dest="token_flag",
        help="EVM token contract address (alternative to positional)",
    )
    parser.add_argument(
        "--chain",
        default="base",
        help="chain id (default: base)",
    )
    parser.add_argument(
        "--payment-header",
        dest="payment_header",
        help="value for the X-PAYMENT request header (x402 v1)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="HTTP timeout in seconds (default: 30)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    args = build_parser().parse_args(argv)

    raw_token = args.token_flag or args.token_pos
    if not raw_token:
        print("provide a token address via --token or as a positional argument", file=sys.stderr)
        return EXIT_ERROR

    token = normalize_token(raw_token)
    if token is None:
        return EXIT_ERROR
    chain = normalize_chain(args.chain)
    if chain is None:
        return EXIT_ERROR
    payment_header = resolve_payment_header(args)

    code, payload = fetch_verdict(
        token,
        chain,
        payment_header=payment_header,
        timeout=args.timeout,
    )
    write_stdout(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
