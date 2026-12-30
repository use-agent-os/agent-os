#!/usr/bin/env python3
"""Report when a number in a JSON response drops below a floor, and when it recovers.

Built for an AgentOS cron script job:

    agentos cron add --every 5m --name budget-floor \\
      --script watch_threshold.py \\
      --script-arg --name --script-arg budget \\
      --script-arg --url --script-arg https://api.example.com/v1/budget \\
      --script-arg --field --script-arg data.remaining \\
      --script-arg --threshold --script-arg 100

The first run only records which side of the threshold the number is on. After
that one line is printed when the number falls below the threshold and one when
it is back at or above it, and nothing in between. A missing, stale or invalid
number exits 1 and leaves the recorded side as it was.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

# Bundled scripts run under AgentOS's own interpreter; the path insert only
# matters in a source checkout where the package is not installed (#2804). A
# copy in ~/.agentos/scripts has fewer parents than the checkout does.
_PARENTS = Path(__file__).resolve().parents
if len(_PARENTS) > 5 and str(_PARENTS[5]) not in sys.path:
    sys.path.insert(0, str(_PARENTS[5]))
from agentos.skill_stdio import configure_utf8_stdio  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))

from _url import require_http_url  # noqa: E402
from _watermark import positive_int, watermark_path  # noqa: E402

USER_AGENT = "AgentOS-cron-watcher/1.0"
#: Stricter than ``Decimal()``, which also takes "NaN", "Infinity" and "1_000".
_NUMBER_RE = re.compile(r"-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?")
#: Epoch timestamps from here up are milliseconds: as seconds, the year 5138.
_EPOCH_MS_FROM = Decimal(10) ** 11
#: How far ahead of this machine's clock an observation may be dated.
_CLOCK_SKEW_S = 300


class ObservationError(Exception):
    """The response holds no usable number; the message is safe to print."""


def parse_number(raw: Any, label: str) -> Decimal:
    """*raw* as a finite ``Decimal``, from a JSON number or a numeric string."""
    if isinstance(raw, str) and _NUMBER_RE.fullmatch(raw.strip()):
        try:
            raw = Decimal(raw.strip())
        except InvalidOperation:  # an exponent out of Decimal's range
            raise ObservationError(f"{label} is out of range") from None
    # Not bool: JSON true is not the number 1.
    if not isinstance(raw, Decimal) or not raw.is_finite():
        raise ObservationError(f"{label} is not a finite number")
    return raw


def _canonical(number: Decimal) -> str:
    """One spelling per value: ``1``, ``1.0`` and ``1e0`` are the same threshold."""
    sign, digits, exponent = number.as_tuple()
    text = "".join(map(str, digits)).lstrip("0")
    stripped = text.rstrip("0")
    if not stripped:
        return "0"
    return f"{'-' if sign else ''}{stripped}e{int(exponent) + len(text) - len(stripped)}"


def _show(number: Decimal) -> str:
    # Plain digits, unless an exponent would print thousands of zeros.
    if abs(number.adjusted()) > 100:
        return str(number)
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _threshold(raw: str) -> Decimal:
    try:
        return parse_number(raw, "the threshold")
    except ObservationError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _scale(raw: str) -> int:
    if not re.fullmatch(r"[0-9]{1,3}", raw):
        raise argparse.ArgumentTypeError(f"expected a whole number from 0 to 999, got {raw!r}")
    return int(raw)


def dig(payload: Any, dotted: str) -> Any:
    node = payload
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            raise ObservationError(f"the response has no field {dotted!r}")
        node = node[part]
    return node


def read_value(payload: Any, field: str, scale: int | None) -> Decimal:
    number = parse_number(dig(payload, field), f"field {field!r}")
    if scale is None:
        return number
    sign, digits, exponent = number.as_tuple()
    if int(exponent) < 0:
        raise ObservationError(f"field {field!r} is not an integer, which --scale needs")
    # Built, not divided: division rounds to the context's 28 digits.
    return Decimal((sign, digits, int(exponent) - scale))


def check_age(payload: Any, field: str, max_age_s: int, now: float) -> None:
    raw = dig(payload, field)
    if isinstance(raw, str) and not _NUMBER_RE.fullmatch(raw.strip()):
        try:
            when = datetime.fromisoformat(raw.strip())
        except ValueError:
            raise ObservationError(f"field {field!r} is not a timestamp") from None
        if when.tzinfo is None:
            raise ObservationError(f"field {field!r} has no time zone")
        stamp = Decimal(when.timestamp())
    else:
        stamp = parse_number(raw, f"field {field!r}")
        if not 0 < stamp < _EPOCH_MS_FROM * 1000:
            raise ObservationError(f"field {field!r} is not a timestamp")
        if stamp >= _EPOCH_MS_FROM:
            stamp /= 1000
    age = Decimal(now) - stamp
    if age < -_CLOCK_SKEW_S:
        raise ObservationError(f"field {field!r} is dated in the future")
    if age > max_age_s:
        raise ObservationError(f"the observation is stale: {int(age)}s old, over {max_age_s}s")


def state_path(name: str, url: str, field: str, threshold: Decimal, scale: int | None) -> Path:
    """One state file per source, metric and threshold.

    The URL goes into the file name as part of a digest only, so a key in its
    query string is not written to disk.
    """
    identity = json.dumps([name, url, field, _canonical(threshold), scale or 0])
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return watermark_path(f"{name}-threshold-{digest}")


def load_below(path: Path) -> bool | None:
    """Whether the last good observation was below the floor; ``None`` before any.

    As in ``_watermark``, a file that is unreadable or not ours counts as none.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    below = raw.get("below") if isinstance(raw, dict) else None
    return below if isinstance(below, bool) else None


def save_below(path: Path, below: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"below": below}), encoding="utf-8")
    tmp.replace(path)


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Hold a redirect to ``http(s)`` and keep ``--header`` values on their host."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:
        require_http_url(newurl, "redirect")
        follow = super().redirect_request(req, fp, code, msg, headers, newurl)
        if follow is not None:
            old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
            same = (old.scheme, old.netloc) == (new.scheme, new.netloc)
            if not same:
                follow.headers = {"User-agent": USER_AGENT, "Accept": "application/json"}
        return follow


def fetch(url: str, headers: dict[str, str]) -> bytes:
    request = urllib.request.Request(url, headers=headers)  # noqa: S310 - http(s) only
    opener = urllib.request.build_opener(_Redirects)
    with opener.open(request, timeout=30) as response:
        body: bytes = response.read()
    return body


def _headers(raw_headers: list[str]) -> dict[str, str]:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    for raw in raw_headers:
        key, _, value = raw.partition(":")
        if not key.strip() or not value.strip():
            raise ValueError
        headers[key.strip()] = value.strip()
    return headers


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Endpoint returning a JSON object")
    parser.add_argument("--name", required=True, help="Name shown in the report line")
    parser.add_argument("--field", required=True, help="Dotted path to the number")
    parser.add_argument(
        "--threshold", required=True, type=_threshold, help="Decimal floor, in scaled units"
    )
    parser.add_argument(
        "--scale",
        type=_scale,
        help="Decimal places of an integer value: 6 reads 1500000 as 1.5",
    )
    parser.add_argument(
        "--timestamp-field",
        default="",
        help="Dotted path to the observation time: epoch seconds or milliseconds, or ISO 8601",
    )
    parser.add_argument(
        "--max-age", type=positive_int, help="Oldest acceptable observation, in seconds"
    )
    parser.add_argument(
        "--header",
        action="append",
        default=[],
        help="Extra request header as 'Key: value'. Repeatable.",
    )
    parser.add_argument(
        "--first-run-reports",
        action="store_true",
        help="Report on the very first run if the number is already below the floor.",
    )
    args = parser.parse_args()
    if bool(args.timestamp_field) != (args.max_age is not None):
        parser.error("--timestamp-field and --max-age go together")
    return args


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def main() -> int:
    configure_utf8_stdio()
    args = _parse_args()

    # stderr is delivered as an alert, so no message below repeats the URL, a
    # header or an exception's text: each can carry a key.
    try:
        target = require_http_url(args.url, "--url")
    except ValueError:
        return _fail("Refusing to fetch: --url must be an http:// or https:// URL")
    try:
        headers = _headers(args.header)
    except ValueError:
        return _fail("A --header is not in the form 'Key: value'")

    try:
        body = fetch(target, headers)
    except urllib.error.HTTPError as exc:
        return _fail(f"{args.name}: request failed: HTTP {exc.code}")
    except (OSError, http.client.HTTPException, ValueError) as exc:
        return _fail(f"{args.name}: request failed: {type(exc).__name__}")

    try:
        payload = json.loads(
            body.decode("utf-8"), parse_int=Decimal, parse_float=Decimal, parse_constant=Decimal
        )
    except (ValueError, InvalidOperation, RecursionError):
        return _fail(f"{args.name}: the response was not valid JSON")

    try:
        if args.timestamp_field:
            check_age(payload, args.timestamp_field, args.max_age, time.time())
        value = read_value(payload, args.field, args.scale)
    except ObservationError as exc:
        return _fail(f"{args.name}: {exc}")

    path = state_path(args.name, target, args.field, args.threshold, args.scale)
    before = load_below(path)
    below = value < args.threshold
    if below == before:
        return 0
    try:
        save_below(path, below)
    except OSError as exc:
        return _fail(f"{args.name}: could not save state: {type(exc).__name__}")

    if before is None and not (args.first_run_reports and below):
        return 0
    now = "is below" if below else "is back at or above"
    print(f"- {args.name}: {args.field} {now} {_show(args.threshold)} (now {_show(value)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
