#!/usr/bin/env python3
"""Read posts, long posts and Articles from the X API v2 with a bounded spend.

The X API is pay-per-use: it bills every resource a response returns, so this
client is built around knowing the price of a call before making it.

* ``--max-posts`` is a hard ceiling on the posts fetched, not a display limit.
  X enforces a per-request minimum (10 for search); a ceiling below it is
  refused rather than silently exceeded.
* ``--max-cost`` refuses to start, or stops between pages, when the worst case
  would pass it. ``--dry-run`` prints that worst case without a request.
* Expansions are off by default. X bills the objects in ``includes`` (since
  2026-11-22), and an author costs twice what the post does.
* Posts already paid for are never dropped: an error on a later page returns
  what was collected, plus the token to resume from.

Read-only: every call is a GET, apart from the optional exchange of an API
key + secret for a bearer token.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

# Bundled scripts run under AgentOS's own interpreter; the path insert only
# matters in a source checkout where the package is not installed (#2804).
_SRC_ROOT = str(Path(__file__).resolve().parents[5])
if _SRC_ROOT not in sys.path:
    sys.path.insert(0, _SRC_ROOT)
from agentos.skill_stdio import configure_utf8_stdio  # noqa: E402

API_BASE = "https://api.x.com"
USER_AGENT = "agentos-x-api-skill/1.0"
KEY_ENV = "X_API_KEY"
SECRET_ENV = "X_API_KEY_SECRET"

# USD list prices, docs.x.com/x-api/getting-started/pricing, read 2026-12-22.
PRICE_POST = 0.005
PRICE_USER = 0.010
#: Media and polls are billed when expanded but have no published rate; the
#: post rate is an assumption.
PRICE_OTHER = 0.005
PRICE_COUNT_RECENT = 0.005
PRICE_COUNT_ALL = 0.010
PRICING_NOTE = (
    "Estimate from X list prices read 2026-12-22, before X's same-day deduplication; "
    "the Developer Console (console.x.com) is authoritative."
)

#: Worst case of billable objects one post can pull in, per ``--expand`` value.
EXPAND_WORST_CASE_USD = {
    "author": PRICE_USER,
    "refs": 2 * PRICE_POST,  # a reply that also quotes
    "media": 4 * PRICE_OTHER,
    "polls": PRICE_OTHER,
}

RECENT_WINDOW = timedelta(days=7)
MAX_LOOKUP_IDS = 100
RETRY_STATUSES = frozenset({500, 502, 503, 504})

_POST_ID_RE = re.compile(r"^[0-9]{1,19}$")
_POST_URL_RE = re.compile(r"^/(?:i/web|i|[A-Za-z0-9_]+)/(?:status|statuses|article)/([0-9]{1,19})")
_ARTICLE_ID_URL_RE = re.compile(r"^/i/article/[0-9]+")
_LIST_URL_RE = re.compile(r"^/i/lists/([0-9]{1,19})")
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,20}$")
_RELATIVE_RE = re.compile(r"^([0-9]+)([mhdw])$")
_X_HOSTS = frozenset({"x.com", "twitter.com", "mobile.x.com", "mobile.twitter.com"})


class XApiError(Exception):
    """A failure the caller can act on; ``payload`` becomes the ``error`` object."""

    def __init__(self, message: str, *, hint: str = "", **details: Any) -> None:
        super().__init__(message)
        self.payload: dict[str, Any] = {"message": message}
        if hint:
            self.payload["hint"] = hint
        self.payload.update({k: v for k, v in details.items() if v not in (None, "", [])})


# ── input parsing ───────────────────────────────────────────────────────────


def _url_path(value: str) -> str | None:
    """The path of an x.com / twitter.com URL, or None when it is not one."""
    candidate = value if "://" in value else f"https://{value}"
    try:
        parts = urlsplit(candidate)
        host = (parts.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return None
    return parts.path if host in _X_HOSTS else None


def parse_post_id(value: str) -> str:
    value = value.strip()
    if _POST_ID_RE.match(value):
        return value
    path = _url_path(value)
    if path is not None:
        if _ARTICLE_ID_URL_RE.match(path):
            raise XApiError(
                f"{value} carries an Article id, which the X API cannot look up",
                hint="Use the link of the post that published the Article: "
                "x.com/<user>/status/<id> or x.com/<user>/article/<id>.",
            )
        match = _POST_URL_RE.match(path)
        if match:
            return match.group(1)
    raise XApiError(f"not a post id or an x.com post link: {value!r}")


def parse_list_id(value: str) -> str:
    value = value.strip()
    if _POST_ID_RE.match(value):
        return value
    match = _LIST_URL_RE.match(_url_path(value) or "")
    if match:
        return match.group(1)
    raise XApiError(f"not a list id or an x.com/i/lists/<id> link: {value!r}")


def parse_handle(value: str) -> str:
    value = value.strip()
    path = _url_path(value) if "/" in value else None
    handle = (path.strip("/").split("/")[0] if path else value).removeprefix("@")
    if not _HANDLE_RE.match(handle):
        raise XApiError(f"not an X handle: {value!r}")
    return handle


def parse_when(value: str, now: datetime) -> datetime:
    """Parse a timestamp; anything without an offset is UTC."""
    text = value.strip()
    relative = _RELATIVE_RE.match(text)
    try:
        if relative:
            unit = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}[relative.group(2)]
            return now - timedelta(**{unit: int(relative.group(1))})
        if text.isdigit() and len(text) in (10, 13):
            seconds = int(text) / (1000 if len(text) == 13 else 1)
            return datetime.fromtimestamp(seconds, UTC)
        # fromisoformat also takes "20261201"; digits alone are too ambiguous here.
        if text.isdigit():
            raise ValueError(text)
        parsed = datetime.fromisoformat(text)
    except (ValueError, OverflowError, OSError) as exc:
        raise XApiError(
            f"cannot read the time {value!r}",
            hint="Use 2026-12-01, 2026-12-01T08:30:00+07:00, a Unix timestamp, "
            "or an age such as 90m, 24h, 7d, 2w.",
        ) from exc
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _rfc3339(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def time_params(args: argparse.Namespace, now: datetime, *, search: bool) -> dict[str, str]:
    """Validate the time window locally, where a mistake costs nothing."""
    start = parse_when(args.start_time, now) if args.start_time else None
    end = parse_when(args.end_time, now) if args.end_time else None
    if search and start and args.since_id:
        raise XApiError("X search takes --start-time or --since-id, not both")
    if search and end and args.until_id:
        raise XApiError("X search takes --end-time or --until-id, not both")
    if start and start >= now:
        raise XApiError(f"--start-time {_rfc3339(start)} is in the future")
    if start and end and start >= end:
        raise XApiError("--start-time must be earlier than --end-time")
    if search and not args.archive:
        oldest = now - RECENT_WINDOW
        for name, moment in (("--start-time", start), ("--end-time", end)):
            if moment and moment < oldest - timedelta(minutes=5):
                raise XApiError(
                    f"{name} {_rfc3339(moment)} is older than the 7 days recent search covers",
                    hint="Add --archive to search the full archive.",
                )
        # "7d" is out of range by the time the request arrives; keep it inside.
        if start:
            start = max(start, oldest + timedelta(minutes=1))
    params: dict[str, str] = {}
    if start:
        params["start_time"] = _rfc3339(start)
    # X refuses an end_time closer than 10 seconds to now; its default is now.
    if end and end < now - timedelta(seconds=15):
        params["end_time"] = _rfc3339(end)
    if args.since_id:
        params["since_id"] = parse_post_id(args.since_id)
    if args.until_id:
        params["until_id"] = parse_post_id(args.until_id)
    return params


# ── cost ────────────────────────────────────────────────────────────────────


@dataclass
class Ledger:
    """Distinct billable resources seen in this run, and what they cost."""

    posts: set[str] = field(default_factory=set)
    users: set[str] = field(default_factory=set)
    other: set[str] = field(default_factory=set)
    requests: int = 0
    flat_usd: float = 0.0

    def add(self, body: dict[str, Any]) -> None:
        data = body.get("data")
        rows = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
        for row in rows:
            if isinstance(row, dict) and "id" in row:
                (self.users if "username" in row and "text" not in row else self.posts).add(
                    str(row["id"])
                )
        includes = body.get("includes")
        for kind, items in (includes if isinstance(includes, dict) else {}).items():
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                key = str(item.get("id") or item.get("media_key") or "")
                if kind in ("tweets", "posts"):
                    self.posts.add(key)
                elif kind == "users":
                    self.users.add(key)
                else:
                    self.other.add(f"{kind}:{key}")

    @property
    def usd(self) -> float:
        return (
            len(self.posts) * PRICE_POST
            + len(self.users) * PRICE_USER
            + len(self.other) * PRICE_OTHER
            + self.flat_usd
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "estimated_usd": round(self.usd, 4),
            "posts": len(self.posts),
            "users": len(self.users),
            "other_objects": len(self.other),
            "requests": self.requests,
            "note": PRICING_NOTE,
        }


def usd_per_post(expand: list[str]) -> float:
    """The most one fetched post can cost with these expansions."""
    return PRICE_POST + sum(EXPAND_WORST_CASE_USD[name] for name in expand)


# ── HTTP ────────────────────────────────────────────────────────────────────

BASE_FIELDS = (
    "id",
    "text",
    "article",
    "attachments",
    "author_id",
    "conversation_id",
    "created_at",
    "entities",
    "in_reply_to_user_id",
    "lang",
    "note_tweet",
    "public_metrics",
    "referenced_tweets",
)
USER_FIELDS = "id,name,username,verified,description,created_at,public_metrics"
MEDIA_FIELDS = "media_key,type,url,preview_image_url,alt_text,duration_ms,variants"
EXPANSIONS = {
    "author": ("author_id",),
    "refs": ("referenced_tweets.id",),
    "media": ("attachments.media_keys", "article.cover_media", "article.media_entities"),
    "polls": ("attachments.poll_ids",),
}
# X's guides and SDKs say ``tweet.fields``/``note_tweet``; its OpenAPI 2.175
# says ``post.fields``/``note_post`` for the same endpoints, with the id-only
# fields below reachable through expansions alone. The first set is preferred
# because it returns author and reference ids without a billed object.
_RENAMED = {
    "note_tweet": "note_post",
    "referenced_tweets.id": "referenced_posts",
}
_NOT_A_POST_FIELD = frozenset({"author_id", "in_reply_to_user_id", "referenced_tweets"})


class XClient:
    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 30.0,
        retries: int = 2,
    ) -> None:
        # Redirects stay off: following one could hand the key to another host.
        self._http = httpx.Client(
            base_url=API_BASE,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=False,
            timeout=timeout,
            transport=transport,
        )
        self.sleep = sleep
        self._retries = retries
        self._token = ""
        self._post_dialect = False
        self.ledger = Ledger()
        self.rate_limit: dict[str, Any] = {}
        self.notes: list[str] = []

    def _bearer(self) -> str:
        if self._token:
            return self._token
        key = re.sub(r"^bearer\s+", "", os.environ.get(KEY_ENV, "").strip(), flags=re.I)
        secret = os.environ.get(SECRET_ENV, "").strip()
        if not key:
            raise XApiError(
                f"{KEY_ENV} is not set",
                hint="Create an app at https://console.x.com and store its Bearer Token: "
                f"agentos env set {KEY_ENV}. This is not XAI_API_KEY.",
            )
        if not all("!" <= char <= "~" for char in key + secret):
            raise XApiError(f"{KEY_ENV} or {SECRET_ENV} contains a space or a non-ASCII character")
        if secret:
            key = self._exchange(key, secret)
        self._token = key
        return key

    def _exchange(self, key: str, secret: str) -> str:
        response = self._send(
            "POST",
            "/oauth2/token",
            data={"grant_type": "client_credentials"},
            auth=(quote(key, safe=""), quote(secret, safe="")),
        )
        body = _json(response)
        token = body.get("access_token")
        if response.status_code != 200 or not isinstance(token, str) or not token:
            raise XApiError(
                f"X refused {KEY_ENV} + {SECRET_ENV} (HTTP {response.status_code})",
                hint=f"If {KEY_ENV} already holds a Bearer Token, unset {SECRET_ENV}.",
                status=response.status_code,
            )
        return token

    def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        for attempt in range(self._retries + 1):
            last = attempt == self._retries
            try:
                response = self._http.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                if last:
                    raise XApiError(f"could not reach the X API: {type(exc).__name__}") from exc
            else:
                if response.status_code not in RETRY_STATUSES or last:
                    return response
            self.sleep(2.0**attempt)
        raise AssertionError("unreachable")

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._bearer()}"}
        response = self._send("GET", path, params=params or {}, headers=headers)
        self.ledger.requests += 1
        for name in ("limit", "remaining", "reset"):
            raw = response.headers.get(f"x-rate-limit-{name}", "")
            if raw.isdigit():
                self.rate_limit[name] = int(raw)
        body = _json(response)
        if response.status_code != 200:
            raise _http_error(response, body)
        self.ledger.add(body)
        return body

    def get_posts(
        self, path: str, params: dict[str, Any], expand: list[str], extra_fields: list[str]
    ) -> dict[str, Any]:
        """GET a post endpoint, settling which field names this account's API takes."""
        if not self._post_dialect:
            try:
                return self.get(path, params | self._field_params(expand, extra_fields))
            except XApiError as exc:
                # A 400 is not billed, so asking again under the new names is free.
                blob = json.dumps(exc.payload)
                old_names = ("tweet.fields", "note_tweet", "referenced_tweets")
                if exc.payload.get("status") != 400 or not any(n in blob for n in old_names):
                    raise
            self._post_dialect = True
            self.notes.append(
                "X only accepted its newer field names here; author and reference ids "
                "may be missing unless --expand author/refs is used."
            )
        return self.get(path, params | self._field_params(expand, extra_fields))

    def _field_params(self, expand: list[str], extra_fields: list[str]) -> dict[str, str]:
        fields = [*BASE_FIELDS, *(name for name in extra_fields if name not in BASE_FIELDS)]
        expansions = [name for group in expand for name in EXPANSIONS[group]]
        if self._post_dialect:
            fields = [_RENAMED.get(name, name) for name in fields if name not in _NOT_A_POST_FIELD]
            expansions = [_RENAMED.get(name, name) for name in expansions]
        params = {("post.fields" if self._post_dialect else "tweet.fields"): ",".join(fields)}
        if expansions:
            params["expansions"] = ",".join(expansions)
        if "author" in expand:
            params["user.fields"] = USER_FIELDS
        if "media" in expand:
            params["media.fields"] = MEDIA_FIELDS
        return params


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


_STATUS_HINTS = {
    401: f"X rejected {KEY_ENV}. It must be the app's Bearer Token, or its API Key with "
    f"{SECRET_ENV} set as well. An xAI key does not work here.",
    402: "The X API account is out of credits; top up at https://console.x.com.",
    403: "This app or access level may not use the endpoint, or the content is restricted.",
    404: "Deleted, private, or never existed.",
}


def _http_error(response: httpx.Response, body: dict[str, Any]) -> XApiError:
    status = response.status_code
    errors = [item for item in _list(body.get("errors")) if isinstance(item, dict)]
    first = errors[0] if errors else {}
    detail = str(body.get("detail") or first.get("message") or first.get("detail") or "")
    hint = _STATUS_HINTS.get(status, "")
    reset_at = None
    if status == 429:
        reset = response.headers.get("x-rate-limit-reset", "")
        if reset.isdigit():
            reset_at = _rfc3339(datetime.fromtimestamp(int(reset), UTC))
        hint = (
            f"Rate limited until {reset_at}; retry after that."
            if reset_at and "usage-capped" not in str(body.get("type"))
            else "Rate limit or usage cap reached; check the Developer Console before retrying."
        )
    return XApiError(
        f"X API HTTP {status}: {detail or body.get('title') or 'no detail given'}",
        hint=hint,
        status=status,
        type=body.get("type"),
        retry_after=response.headers.get("retry-after"),
        reset_at=reset_at,
        errors=errors,
    )


# ── normalizing ─────────────────────────────────────────────────────────────


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _post_url(post_id: str, username: str = "") -> str:
    return f"https://x.com/{username or 'i'}/status/{post_id}"


def _expand_links(text: str, entities: dict[str, Any]) -> tuple[str, list[str]]:
    """Replace t.co wrappers with their targets, and undo X's HTML escaping."""
    links: list[str] = []
    for item in _list(entities.get("urls")):
        short, target = _dict(item).get("url"), _dict(item).get("expanded_url")
        if short and target:
            text = text.replace(short, target)
            if target not in links:
                links.append(target)
    return html.unescape(text), links


def _article(raw: dict[str, Any], media: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The Article body. X documents ``article`` only as "object", so read it leniently."""
    body = next(
        (raw[k] for k in ("plain_text", "text", "body") if isinstance(raw.get(k), str) and raw[k]),
        "",
    )
    if not body:
        blocks = _list(_dict(raw.get("content_state")).get("blocks"))
        body = "\n\n".join(str(_dict(b).get("text") or "") for b in blocks).strip()
    keys = [raw.get("cover_media"), *_list(raw.get("media_entities"))]
    found = [media[key] for key in keys if isinstance(key, str) and key in media]
    result: dict[str, Any] = {
        "title": raw.get("title") or "",
        "preview": raw.get("preview_text") or "",
        "text": body,
        "body_available": bool(body),
    }
    if found:
        result["media"] = found
    return result


def _media(item: dict[str, Any]) -> dict[str, Any]:
    variants = [v for v in map(_dict, _list(item.get("variants"))) if v.get("url")]
    best = max(variants, key=lambda v: v.get("bit_rate") or 0, default={})
    fields = {
        "type": item.get("type"),
        "url": item.get("url") or best.get("url") or item.get("preview_image_url"),
        "preview_url": item.get("preview_image_url"),
        "alt_text": item.get("alt_text"),
        "duration_ms": item.get("duration_ms"),
    }
    return {key: value for key, value in fields.items() if value is not None}


class Normalizer:
    """Turns raw posts into one flat shape, whichever field names X used."""

    def __init__(self, *, extra_fields: list[str], raw: bool) -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.media: dict[str, dict[str, Any]] = {}
        self.polls: dict[str, dict[str, Any]] = {}
        self.posts: dict[str, dict[str, Any]] = {}
        self._extra = extra_fields
        self._raw = raw

    def learn(self, body: dict[str, Any]) -> None:
        includes = _dict(body.get("includes"))
        for user in map(_dict, _list(includes.get("users"))):
            self.users[str(user.get("id"))] = user
        for item in map(_dict, _list(includes.get("media"))):
            self.media[str(item.get("media_key"))] = _media(item)
        for poll in map(_dict, _list(includes.get("polls"))):
            self.polls[str(poll.get("id"))] = poll
        for post in map(_dict, [*_list(includes.get("tweets")), *_list(includes.get("posts"))]):
            self.posts[str(post.get("id"))] = post

    def post(self, raw: dict[str, Any], *, nested: bool = False) -> dict[str, Any]:
        post_id = str(raw.get("id"))
        note = _dict(raw.get("note_tweet") or raw.get("note_post"))
        entities = _dict(note.get("entities") or raw.get("entities"))
        text, links = _expand_links(str(note.get("text") or raw.get("text") or ""), entities)
        author_id = raw.get("author_id")
        user = self.users.get(str(author_id), {})
        username = str(user.get("username") or raw.get("username") or "")
        references = [
            _dict(ref) for ref in _list(raw.get("referenced_tweets") or raw.get("referenced_posts"))
        ]
        is_article = bool(raw.get("article")) or any("/i/article/" in link for link in links)
        kind = (
            "retweet"
            if any(ref.get("type") == "retweeted" for ref in references)
            else "article"
            if is_article
            else "long_post"
            if note.get("text")
            else "post"
        )
        author = {"id": author_id, "username": username, "name": user.get("name")}
        out: dict[str, Any] = {
            "id": post_id,
            "url": _post_url(post_id, username),
            "kind": kind,
            "created_at": raw.get("created_at"),
            "author": {key: value for key, value in author.items() if value},
            "text": text,
        }
        if is_article:
            out["article"] = _article(_dict(raw.get("article")), self.media)
        if references:
            out["references"] = [self._reference(ref, nested=nested) for ref in references]
        if links:
            out["links"] = links
        attachments = _dict(raw.get("attachments"))
        media = [self.media[k] for k in _list(attachments.get("media_keys")) if k in self.media]
        if media:
            out["media"] = media
        elif attachments.get("media_keys"):
            out["media_count"] = len(attachments["media_keys"])
        polls = [self.polls[k] for k in _list(attachments.get("poll_ids")) if k in self.polls]
        if polls:
            out["polls"] = polls
        for name in ("conversation_id", "lang"):
            if raw.get(name):
                out[name] = raw[name]
        if raw.get("public_metrics"):
            out["metrics"] = raw["public_metrics"]
        extra = {name: raw[name] for name in self._extra if name in raw}
        if extra:
            out["extra"] = extra
        if self._raw and not nested:
            out["raw"] = raw
        return out

    def _reference(self, ref: dict[str, Any], *, nested: bool) -> dict[str, Any]:
        ref_id = str(ref.get("id"))
        out: dict[str, Any] = {"type": ref.get("type"), "id": ref_id, "url": _post_url(ref_id)}
        if not nested and ref_id in self.posts:
            out["post"] = self.post(self.posts[ref_id], nested=True)
        return out


# ── fetching ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PageSpec:
    """One paginated endpoint, with the request sizes X accepts for it."""

    path: str
    params: dict[str, Any]
    min_page: int
    max_page: int
    token_param: str = "pagination_token"
    #: Seconds between pages; full-archive search allows one request a second.
    pause: float = 0.0


def check_page_limits(args: argparse.Namespace, spec: PageSpec) -> None:
    if args.max_posts < spec.min_page:
        raise XApiError(
            f"X returns, and bills, at least {spec.min_page} posts per request here; "
            f"--max-posts {args.max_posts} is below that",
            hint=f"Use --max-posts {spec.min_page} or more.",
        )
    if args.page_size and not spec.min_page <= args.page_size <= spec.max_page:
        raise XApiError(f"--page-size must be {spec.min_page}-{spec.max_page} here")


def next_page_size(remaining: int, spec: PageSpec, page_size: int | None) -> int:
    """The next request size, or 0 when none fits under the ceiling.

    Leaves room for a last page: 107 posts go as 97 + 10, because 100 would
    strand 7 below X's minimum of 10.
    """
    if remaining < spec.min_page:
        return 0
    size = min(remaining, page_size or spec.max_page)
    left = remaining - size
    if 0 < left < spec.min_page and remaining - spec.min_page >= spec.min_page:
        size = min(size, remaining - spec.min_page)
    return size


def check_budget(args: argparse.Namespace, worst_case_usd: float, *, spent: float = 0.0) -> None:
    if args.max_cost is not None and spent + worst_case_usd > args.max_cost + 1e-9:
        raise XApiError(
            f"worst case ${spent + worst_case_usd:.3f} is over --max-cost ${args.max_cost:.3f}",
            hint="Lower --max-posts, drop --expand, or raise --max-cost.",
        )


def fetch_pages(
    client: XClient, args: argparse.Namespace, spec: PageSpec, normalizer: Normalizer
) -> dict[str, Any]:
    posts: list[dict[str, Any]] = []
    errors: list[Any] = []
    result: dict[str, Any] = {}
    token: str | None = args.next_token
    pages = 0
    # Under-filled pages are normal, so allow some slack but never loop freely.
    max_pages = args.max_pages or args.max_posts // (args.page_size or spec.max_page) + 5
    while True:
        size = next_page_size(args.max_posts - len(posts), spec, args.page_size)
        if not size:
            stopped = "max_posts"
            break
        if pages >= max_pages:
            stopped = "max_pages"
            break
        try:
            check_budget(args, size * usd_per_post(args.expand), spent=client.ledger.usd)
        except XApiError:
            if not pages:
                raise
            stopped = "max_cost"
            break
        params = spec.params | {"max_results": size} | ({spec.token_param: token} if token else {})
        if pages and spec.pause:
            client.sleep(spec.pause)
        try:
            body = client.get_posts(spec.path, params, args.expand, args.fields)
        except XApiError as exc:
            if not posts:
                raise
            result["error"] = exc.payload
            stopped = "error"
            break
        pages += 1
        normalizer.learn(body)
        posts.extend(normalizer.post(row) for row in map(_dict, _list(body.get("data"))))
        errors.extend(_list(body.get("errors")))
        meta = _dict(body.get("meta"))
        token = meta.get("next_token")
        if not token:
            stopped = "end_of_results"
            break
    result |= {"posts": posts, "stopped": stopped}
    if token:
        result["next_token"] = token
    if posts:
        # Ids grow with time; string order would break where their length changes.
        result["newest_id"] = max((p["id"] for p in posts), key=_id_key)
        result["oldest_id"] = min((p["id"] for p in posts), key=_id_key)
    if errors:
        result["errors"] = errors
    return result


def _id_key(value: str) -> int:
    return int(value) if value.isdigit() else 0


def lookup_posts(
    client: XClient, args: argparse.Namespace, ids: list[str], normalizer: Normalizer
) -> dict[str, Any]:
    body = client.get_posts("/2/tweets", {"ids": ",".join(ids)}, args.expand, args.fields)
    normalizer.learn(body)
    posts = [normalizer.post(row) for row in map(_dict, _list(body.get("data")))]
    result: dict[str, Any] = {"posts": posts}
    if body.get("errors"):
        result["errors"] = body["errors"]
    if not posts:
        first = _dict(next(iter(_list(body.get("errors"))), {}))
        raise XApiError(
            str(first.get("detail") or "X returned none of the requested posts"),
            hint="Deleted, protected, or from a suspended account.",
            errors=_list(body.get("errors")),
        )
    return result


# ── commands ────────────────────────────────────────────────────────────────


@dataclass
class Context:
    args: argparse.Namespace
    client: XClient
    now: datetime

    def normalizer(self) -> Normalizer:
        return Normalizer(extra_fields=self.args.fields, raw=self.args.raw)

    def plan(self, path: str, params: dict[str, Any], worst_case_usd: float) -> dict[str, Any]:
        """The ``--dry-run`` answer: what would be sent, and the most it can cost."""
        return {
            "dry_run": True,
            "request": {"method": "GET", "url": API_BASE + path, "params": params},
            "worst_case_usd": round(worst_case_usd, 4),
            "note": PRICING_NOTE,
        }


def _search_spec(args: argparse.Namespace, query: str, window: dict[str, str]) -> PageSpec:
    params: dict[str, Any] = {"query": query} | window
    if args.sort:
        params["sort_order"] = args.sort
    archive = bool(args.archive)
    return PageSpec(
        path=f"/2/tweets/search/{'all' if archive else 'recent'}",
        params=params,
        min_page=10,
        max_page=500 if archive else 100,
        token_param="next_token",
        pause=1.1 if archive else 0.0,
    )


def _build_query(args: argparse.Namespace) -> str:
    """Append the convenience filters; the caller's own query is grouped first."""
    query = " ".join(args.query).strip()
    if not query:
        raise XApiError("the search query is empty")
    filters = [
        f"-is:{ {'retweets': 'retweet', 'replies': 'reply'}[name] }" for name in args.exclude
    ]
    if args.lang:
        filters.append(f"lang:{args.lang}")
    # X binds OR tighter than AND since 2026-12-04; parentheses make both agree.
    if filters and re.search(r"\bOR\b", query):
        query = f"({query})"
    return " ".join([query, *filters])


def _run_pages(ctx: Context, spec: PageSpec, *, overhead_usd: float = 0.0) -> dict[str, Any]:
    check_page_limits(ctx.args, spec)
    worst = ctx.args.max_posts * usd_per_post(ctx.args.expand) + overhead_usd
    if ctx.args.dry_run:
        size = next_page_size(ctx.args.max_posts, spec, ctx.args.page_size)
        return ctx.plan(spec.path, spec.params | {"max_results": size}, worst)
    check_budget(ctx.args, worst - overhead_usd, spent=ctx.client.ledger.usd)
    return fetch_pages(ctx.client, ctx.args, spec, ctx.normalizer())


def cmd_post(ctx: Context) -> dict[str, Any]:
    ids = list(dict.fromkeys(parse_post_id(value) for value in ctx.args.posts))
    if len(ids) > MAX_LOOKUP_IDS:
        raise XApiError(f"at most {MAX_LOOKUP_IDS} posts per call, got {len(ids)}")
    worst = len(ids) * usd_per_post(ctx.args.expand)
    if ctx.args.dry_run:
        return ctx.plan("/2/tweets", {"ids": ",".join(ids)}, worst)
    check_budget(ctx.args, worst)
    return lookup_posts(ctx.client, ctx.args, ids, ctx.normalizer())


def cmd_search(ctx: Context) -> dict[str, Any]:
    query = _build_query(ctx.args)
    spec = _search_spec(ctx.args, query, time_params(ctx.args, ctx.now, search=True))
    return {"query": query} | _run_pages(ctx, spec)


def _timeline(ctx: Context, endpoint: str) -> dict[str, Any]:
    args = ctx.args
    params: dict[str, Any] = dict(time_params(args, ctx.now, search=False))
    if getattr(args, "exclude", None):
        params["exclude"] = ",".join(args.exclude)
    if bool(args.handle) == bool(args.user_id):
        raise XApiError("give either a handle or --user-id")
    if args.user_id and not _POST_ID_RE.match(args.user_id):
        raise XApiError(f"--user-id must be numeric, got {args.user_id!r}")
    handle = parse_handle(args.handle) if args.handle else ""
    overhead = PRICE_USER if handle else 0.0

    def spec(user_id: str) -> PageSpec:
        return PageSpec(f"/2/users/{user_id}/{endpoint}", params, min_page=5, max_page=100)

    # Everything local is checked before the handle lookup, which is billed.
    check_page_limits(args, spec("0"))
    if args.dry_run:
        return _run_pages(ctx, spec(args.user_id or f"<id of @{handle}>"), overhead_usd=overhead)
    check_budget(args, args.max_posts * usd_per_post(args.expand) + overhead)
    if not handle:
        return _run_pages(ctx, spec(args.user_id))
    user = _dict(
        ctx.client.get(f"/2/users/by/username/{handle}", {"user.fields": USER_FIELDS}).get("data")
    )
    if not user.get("id"):
        raise XApiError(f"no X account @{handle}, or it is suspended")
    result = _run_pages(ctx, spec(str(user["id"])))
    if endpoint == "tweets":
        # The timeline has one author, already paid for by the lookup above.
        for post in result["posts"]:
            post["author"] = {k: user.get(k) for k in ("id", "username", "name")}
            post["url"] = _post_url(post["id"], str(user["username"]))
    return {"user": user} | result


def cmd_user(ctx: Context) -> dict[str, Any]:
    return _timeline(ctx, "tweets")


def cmd_mentions(ctx: Context) -> dict[str, Any]:
    return _timeline(ctx, "mentions")


def cmd_quotes(ctx: Context) -> dict[str, Any]:
    params = {"exclude": ",".join(ctx.args.exclude)} if ctx.args.exclude else {}
    path = f"/2/tweets/{parse_post_id(ctx.args.post)}/quote_tweets"
    return _run_pages(ctx, PageSpec(path, params, min_page=10, max_page=100))


def cmd_list(ctx: Context) -> dict[str, Any]:
    path = f"/2/lists/{parse_list_id(ctx.args.list)}/tweets"
    return _run_pages(ctx, PageSpec(path, {}, min_page=1, max_page=100))


def cmd_thread(ctx: Context) -> dict[str, Any]:
    """A post's conversation: the root by lookup, the replies by search."""
    args = ctx.args
    post_id = parse_post_id(args.post)
    window = time_params(args, ctx.now, search=True)
    # Up to two lookups: the post given, and the root when it is a reply.
    overhead = 2 * usd_per_post(args.expand)
    suffix = " from:<author id>" if args.author_only else ""
    draft = _search_spec(args, f"conversation_id:<root of {post_id}>{suffix}", window)
    check_page_limits(args, draft)
    if args.dry_run:
        return _run_pages(ctx, draft, overhead_usd=overhead)
    check_budget(args, args.max_posts * usd_per_post(args.expand) + overhead)

    normalizer = ctx.normalizer()
    root = lookup_posts(ctx.client, args, [post_id], normalizer)["posts"][0]
    root_id = str(root.get("conversation_id") or post_id)
    if root_id != post_id:
        try:
            root = lookup_posts(ctx.client, args, [root_id], normalizer)["posts"][0]
        except XApiError:
            root = {"id": root_id, "unavailable": True}
            ctx.client.notes.append("The post that started this conversation is not readable.")
    query = f"conversation_id:{root_id}"
    if args.author_only:
        author_id = _dict(root.get("author")).get("id")
        if not author_id:
            raise XApiError(
                "X did not say who wrote the root post, so --author-only cannot be applied",
                hint="Retry with --expand author.",
            )
        query += f" from:{author_id}"
    created = str(root.get("created_at") or "")
    if created and not args.archive and parse_when(created, ctx.now) < ctx.now - RECENT_WINDOW:
        ctx.client.notes.append(
            "The conversation started over 7 days ago: replies older than that need --archive."
        )
    try:
        result = _run_pages(ctx, _search_spec(args, query, window))
    except XApiError as exc:
        # The root is paid for; hand it over with the failure.
        result = {"posts": [], "stopped": "error", "error": exc.payload}
    result["posts"].sort(key=lambda post: _id_key(post["id"]))
    return {"query": query, "root": root} | result


def cmd_count(ctx: Context) -> dict[str, Any]:
    args = ctx.args
    query = _build_query(args)
    params: dict[str, Any] = {"query": query, "granularity": args.granularity}
    params |= time_params(args, ctx.now, search=True)
    path = f"/2/tweets/counts/{'all' if args.archive else 'recent'}"
    price = PRICE_COUNT_ALL if args.archive else PRICE_COUNT_RECENT
    max_pages = args.max_pages or 1
    if args.dry_run:
        return {"query": query} | ctx.plan(path, params, price * max_pages)
    check_budget(args, price * max_pages)
    total = 0
    buckets: list[dict[str, Any]] = []
    token = args.next_token
    result: dict[str, Any] = {"query": query}
    for page in range(max_pages):
        try:
            body = ctx.client.get(path, params | ({"next_token": token} if token else {}))
        except XApiError as exc:
            if not page:
                raise
            result["error"] = exc.payload
            break
        ctx.client.ledger.flat_usd += price
        for row in map(_dict, _list(body.get("data"))):
            count = row.get("tweet_count", row.get("post_count", 0))
            total += count
            buckets.append({"start": row.get("start"), "end": row.get("end"), "count": count})
        token = _dict(body.get("meta")).get("next_token")
        if not token:
            break
    buckets.sort(key=lambda bucket: str(bucket["start"]))
    result |= {"total": total, "complete": not token, "buckets": buckets}
    if token:
        result["next_token"] = token
    return result


def cmd_users(ctx: Context) -> dict[str, Any]:
    args = ctx.args
    values = [parse_post_id(v) if args.ids else parse_handle(v) for v in args.users]
    values = list(dict.fromkeys(values))
    if len(values) > MAX_LOOKUP_IDS:
        raise XApiError(f"at most {MAX_LOOKUP_IDS} accounts per call, got {len(values)}")
    path, name = ("/2/users", "ids") if args.ids else ("/2/users/by", "usernames")
    params = {name: ",".join(values), "user.fields": USER_FIELDS}
    worst = len(values) * PRICE_USER
    if args.dry_run:
        return ctx.plan(path, params, worst)
    check_budget(args, worst)
    body = ctx.client.get(path, params)
    result: dict[str, Any] = {"users": _list(body.get("data"))}
    if body.get("errors"):
        result["errors"] = body["errors"]
    return result


def cmd_usage(ctx: Context) -> dict[str, Any]:
    params = {
        "days": ctx.args.days,
        "usage.fields": "cap_reset_day,daily_project_usage,project_cap,project_usage",
    }
    if ctx.args.dry_run:
        return ctx.plan("/2/usage/tweets", params, 0.0)
    return {"usage": _dict(ctx.client.get("/2/usage/tweets", params).get("data"))}


# ── CLI ─────────────────────────────────────────────────────────────────────


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _usd(value: str) -> float:
    number = float(value)
    if not 0 <= number < float("inf"):
        raise argparse.ArgumentTypeError("must be a non-negative amount in USD")
    return number


def _csv(choices: tuple[str, ...] | None = None) -> Callable[[str], list[str]]:
    def parse(value: str) -> list[str]:
        items = list(dict.fromkeys(item.strip() for item in value.split(",") if item.strip()))
        unknown = [item for item in items if choices is not None and item not in choices]
        if unknown:
            raise argparse.ArgumentTypeError(
                f"unknown value {', '.join(unknown)}; choose from {', '.join(choices or ())}"
            )
        return items

    return parse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="x_api.py", description="Read posts from the X API v2 with a bounded spend."
    )

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dry-run", action="store_true", help="print the request and worst cost")
    common.add_argument("--max-cost", type=_usd, metavar="USD", help="never spend more than this")
    common.add_argument("--out", type=Path, help="write the full JSON here, a summary to stdout")
    common.add_argument("--timeout", type=float, default=30.0, help="seconds per request")

    reading = argparse.ArgumentParser(add_help=False)
    reading.add_argument(
        "--expand",
        type=_csv(tuple(EXPANSIONS)),
        default=[],
        help="attach related objects, each billed: author,refs,media,polls",
    )
    reading.add_argument(
        "--fields", type=_csv(), default=[], help="extra post fields, returned under 'extra'"
    )
    reading.add_argument("--raw", action="store_true", help="include X's own object per post")

    paging = argparse.ArgumentParser(add_help=False)
    paging.add_argument("--max-posts", type=_positive_int, default=10, help="hard ceiling (10)")
    paging.add_argument("--page-size", type=_positive_int, help="posts per request")
    paging.add_argument("--max-pages", type=_positive_int, help="most requests to make")
    paging.add_argument("--next-token", help="resume where an earlier identical call stopped")

    window = argparse.ArgumentParser(add_help=False)
    window.add_argument("--start-time", "--since", help="inclusive; ISO 8601, Unix, or 24h/7d")
    window.add_argument("--end-time", "--until", help="exclusive; same formats")
    window.add_argument("--since-id", help="only posts newer than this id or link")
    window.add_argument("--until-id", help="only posts older than this id or link")

    archive = argparse.ArgumentParser(add_help=False)
    archive.add_argument("--archive", action="store_true", help="all of X, not the last 7 days")

    sorting = argparse.ArgumentParser(add_help=False)
    sorting.add_argument("--sort", choices=("recency", "relevancy"))

    excluding = argparse.ArgumentParser(add_help=False)
    excluding.add_argument("--exclude", type=_csv(("replies", "retweets")), default=[])

    querying = argparse.ArgumentParser(add_help=False)
    querying.add_argument("query", nargs="+", help="X search query, quoted")
    querying.add_argument("--lang", help="language code, e.g. en, vi, ja")

    sub = parser.add_subparsers(dest="command", required=True)

    def add(
        name: str,
        handler: Callable[[Context], dict[str, Any]],
        summary: str,
        *parents: argparse.ArgumentParser,
    ) -> argparse.ArgumentParser:
        command = sub.add_parser(name, help=summary, description=summary, parents=[*parents])
        command.set_defaults(handler=handler)
        return command

    post = add("post", cmd_post, "Read posts by id or link", common, reading)
    post.add_argument("posts", nargs="+", metavar="ID_OR_URL")

    listing = (common, reading, paging)
    add(
        "search",
        cmd_search,
        "Search posts",
        *listing,
        window,
        archive,
        sorting,
        excluding,
        querying,
    )

    for name, handler, summary, extra in (
        ("user", cmd_user, "Read an account's posts", (excluding,)),
        ("mentions", cmd_mentions, "Read posts that mention an account", ()),
    ):
        command = add(name, handler, summary, *listing, window, *extra)
        command.add_argument("handle", nargs="?", help="@handle or profile link")
        command.add_argument("--user-id", help="numeric id; saves the $0.010 handle lookup")

    thread = add("thread", cmd_thread, "Read a conversation", *listing, window, archive, sorting)
    thread.add_argument("post", metavar="ID_OR_URL")
    thread.add_argument("--author-only", action="store_true", help="only the root author's posts")

    quotes = add("quotes", cmd_quotes, "Read quotes of a post", *listing, excluding)
    quotes.add_argument("post", metavar="ID_OR_URL")

    list_ = add("list", cmd_list, "Read an X list", *listing)
    list_.add_argument("list", metavar="ID_OR_URL")

    count = add(
        "count",
        cmd_count,
        "Count matches without reading",
        common,
        window,
        archive,
        excluding,
        querying,
    )
    count.add_argument("--granularity", choices=("minute", "hour", "day"), default="day")
    count.add_argument("--max-pages", type=_positive_int, help="requests to make (1), each billed")
    count.add_argument("--next-token")

    users = add("users", cmd_users, "Look up accounts", common)
    users.add_argument("users", nargs="+", metavar="HANDLE")
    users.add_argument("--ids", action="store_true", help="the arguments are numeric user ids")

    usage = add("usage", cmd_usage, "Show the project's post usage", common)
    usage.add_argument("--days", type=int, default=7, choices=range(1, 91), metavar="1-90")
    return parser


def _summary(payload: dict[str, Any], path: Path) -> dict[str, Any]:
    summary = {key: value for key, value in payload.items() if not isinstance(value, list)}
    summary.pop("root", None)
    summary["saved_to"] = str(path)
    for key in ("posts", "users", "buckets"):
        if key in payload:
            summary[f"{key}_count"] = len(payload[key])
    for key in ("notes", "errors"):
        if key in payload:
            summary[key] = payload[key]
    return summary


def _print(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def main(
    argv: list[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    now: datetime | None = None,
) -> int:
    configure_utf8_stdio()
    args = build_parser().parse_args(argv)
    client = XClient(transport=transport, sleep=sleep, timeout=args.timeout)
    payload: dict[str, Any] = {"ok": True, "command": args.command}
    if args.out and not args.out.parent.is_dir():
        # Found out before the request rather than after paying for it.
        _print({"ok": False, "error": {"message": f"no such directory: {args.out.parent}"}})
        return 1
    try:
        payload |= args.handler(Context(args, client, now or datetime.now(UTC)))
        payload["ok"] = "error" not in payload
    except XApiError as exc:
        payload |= {"ok": False, "error": exc.payload}

    incomplete = [
        post["id"]
        for post in [*payload.get("posts", []), payload.get("root") or {}]
        if post.get("kind") == "article" and not post["article"]["body_available"]
    ]
    if incomplete:
        client.notes.append(
            f"X returned no body for Article {', '.join(incomplete)}: title and preview only."
        )
    if not args.dry_run:
        payload["cost"] = client.ledger.as_dict()
        if client.rate_limit:
            payload["rate_limit"] = client.rate_limit
    if client.notes:
        payload["notes"] = client.notes

    if args.out:
        try:
            text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            args.out.write_text(text, encoding="utf-8")
        except OSError as exc:
            # Paid data must not vanish with a full disk: print it instead.
            payload["notes"] = [*client.notes, f"could not write {args.out}: {exc.strerror}"]
            _print(payload)
            return 1
        _print(_summary(payload, args.out))
    else:
        _print(payload)
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
