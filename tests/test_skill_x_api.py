"""The bundled ``x_api`` skill: what it sends to X, and what it lets a call cost.

Every request is answered by an in-process ``httpx.MockTransport``; nothing
here reaches the network or needs a key.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "src/agentos/skills/bundled/x_api/scripts/x_api.py"
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
KEY = "AAAAtestbearer%3D"

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(scope="module")
def x_api() -> ModuleType:
    spec = importlib.util.spec_from_file_location("x_api_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["x_api_under_test"] = module
    spec.loader.exec_module(module)
    return module


class Harness:
    """Runs the CLI against a fake X, recording requests and sleeps."""

    def __init__(self, module: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
        self._module = module
        self._capsys = capsys
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self.code = 0

    def __call__(self, *argv: str, reply: Handler | list[Any] | None = None) -> dict[str, Any]:
        self.requests.clear()
        self.sleeps.clear()
        queue = list(reply) if isinstance(reply, list) else None

        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if queue is not None:
                item = queue.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item if isinstance(item, httpx.Response) else httpx.Response(200, json=item)
            assert callable(reply), f"unexpected request to {request.url}"
            return reply(request)

        self.code = self._module.main(
            list(argv),
            transport=httpx.MockTransport(handle),
            sleep=self.sleeps.append,
            now=NOW,
        )
        result: dict[str, Any] = json.loads(self._capsys.readouterr().out)
        return result

    def params(self, index: int = 0) -> dict[str, str]:
        return dict(self.requests[index].url.params)


@pytest.fixture
def run(
    x_api: ModuleType, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Harness:
    monkeypatch.setenv("X_API_KEY", KEY)
    monkeypatch.delenv("X_API_KEY_SECRET", raising=False)
    return Harness(x_api, capsys)


def _post(post_id: int | str, **fields: Any) -> dict[str, Any]:
    return {"id": str(post_id), "text": f"post {post_id}", "author_id": "7"} | fields


def _page(start: int, count: int, token: str | None = None) -> dict[str, Any]:
    meta: dict[str, Any] = {"result_count": count}
    if token:
        meta["next_token"] = token
    return {"data": [_post(start - i) for i in range(count)], "meta": meta}


# ── credentials ─────────────────────────────────────────────────────────────


def test_x_api_key_is_the_bearer_token(run: Harness) -> None:
    assert run("post", "20", reply=[{"data": [_post(20)]}])["ok"] is True
    assert run.requests[0].url.host == "api.x.com"
    assert run.requests[0].headers["authorization"] == f"Bearer {KEY}"


def test_the_xai_key_is_never_used(run: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("X_API_KEY")
    monkeypatch.setenv("XAI_API_KEY", "xai-secret")
    result = run("post", "20")
    assert run.code == 1
    assert not run.requests
    assert "X_API_KEY is not set" in result["error"]["message"]


def test_key_and_secret_are_exchanged_once_for_a_token(
    run: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("X_API_KEY", "consumer")
    monkeypatch.setenv("X_API_KEY_SECRET", "s3cret")
    token = {"token_type": "bearer", "access_token": "minted"}
    run("search", "a", "--max-posts", "20", "--page-size", "10",
        reply=[token, _page(90, 10, "n"), _page(80, 10)])  # fmt: skip
    exchange, *reads = run.requests
    assert (exchange.method, exchange.url.path) == ("POST", "/oauth2/token")
    basic = base64.b64encode(b"consumer:s3cret").decode()
    assert exchange.headers["authorization"] == f"Basic {basic}"
    assert [r.headers["authorization"] for r in reads] == ["Bearer minted"] * 2


def test_a_rejected_key_is_explained_and_not_echoed(run: Harness) -> None:
    result = run("post", "20", reply=[httpx.Response(401, json={"title": "Unauthorized"})])
    assert run.code == 1
    assert result["error"]["status"] == 401
    assert "Bearer Token" in result["error"]["hint"]
    assert KEY not in json.dumps(result)


def test_a_redirect_is_not_followed_with_the_key(run: Harness) -> None:
    moved = httpx.Response(302, headers={"location": "https://evil.example/"})
    assert run("post", "20", reply=[moved])["ok"] is False
    assert len(run.requests) == 1


# ── what a post turns into ──────────────────────────────────────────────────


@pytest.mark.parametrize("field", ["note_tweet", "note_post"])
def test_a_long_post_is_returned_in_full(run: Harness, field: str) -> None:
    full = "dài &amp; đủ " * 60 + "https://t.co/a"
    note = {
        "text": full,
        "entities": {"urls": [{"url": "https://t.co/a", "expanded_url": "https://example.com/x"}]},
    }
    result = run(
        "post", "20", reply=[{"data": [_post(20, text="dài… https://t.co/z") | {field: note}]}]
    )
    post = result["posts"][0]
    assert post["kind"] == "long_post"
    assert post["text"] == "dài & đủ " * 60 + "https://example.com/x"
    assert post["links"] == ["https://example.com/x"]


@pytest.mark.parametrize(
    "body",
    [
        {"plain_text": "First.\n\nSecond."},
        {"text": "First.\n\nSecond."},
        {"content_state": {"blocks": [{"text": "First."}, {"text": "Second."}]}},
    ],
)
def test_an_article_is_returned_in_full(run: Harness, body: dict[str, Any]) -> None:
    article = {"title": "Headline", "preview_text": "First", "cover_media": "3_1"} | body
    response = {
        "data": [_post(20, text="https://t.co/a", article=article)],
        "includes": {"media": [{"media_key": "3_1", "type": "photo", "url": "https://img/1"}]},
    }
    result = run("post", "https://x.com/u/article/20", "--expand", "media", reply=[response])
    post = result["posts"][0]
    assert post["kind"] == "article"
    assert post["article"] == {
        "title": "Headline",
        "preview": "First",
        "text": "First.\n\nSecond.",
        "body_available": True,
        "media": [{"type": "photo", "url": "https://img/1"}],
    }
    assert "article" in run.params()["tweet.fields"].split(",")


def test_an_article_without_a_body_says_so(run: Harness) -> None:
    link = {"url": "https://t.co/a", "expanded_url": "https://x.com/i/article/99"}
    post = _post(20, text="https://t.co/a", entities={"urls": [link]})
    result = run("post", "20", reply=[{"data": [post]}])
    assert result["posts"][0]["article"]["body_available"] is False
    assert "title and preview only" in result["notes"][0]


def test_quotes_retweets_media_and_author_are_attached(run: Harness) -> None:
    response = {
        "data": [
            _post(30, referenced_tweets=[{"type": "retweeted", "id": "20"}]),
            _post(31, referenced_tweets=[{"type": "quoted", "id": "20"}],
                  attachments={"media_keys": ["7_1"]}),
        ],
        "includes": {
            "users": [{"id": "7", "username": "ann", "name": "Ann"}],
            "tweets": [_post(20, author_id="8", note_tweet={"text": "the original, in full"})],
            "media": [{"media_key": "7_1", "type": "video", "variants": [
                {"url": "https://v/lo", "bit_rate": 1}, {"url": "https://v/hi", "bit_rate": 9}]}],
        },
    }  # fmt: skip
    result = run("post", "30", "31", "--expand", "author,refs,media", reply=[response])
    retweet, quote = result["posts"]
    assert retweet["kind"] == "retweet"
    assert retweet["references"][0]["post"]["text"] == "the original, in full"
    assert quote["author"] == {"id": "7", "username": "ann", "name": "Ann"}
    assert quote["url"] == "https://x.com/ann/status/31"
    assert quote["media"] == [{"type": "video", "url": "https://v/hi"}]
    # Three posts, one account, one video: everything returned is counted.
    assert result["cost"]["posts"] == 3
    assert result["cost"]["estimated_usd"] == pytest.approx(3 * 0.005 + 0.010 + 0.005)


def test_newer_field_names_are_tried_when_x_refuses_the_old_ones(run: Harness) -> None:
    refusal = httpx.Response(
        400,
        json={"errors": [{"message": "The query parameter [tweet.fields] is not valid"}]},
    )
    pages = [refusal, _page(90, 10, "n"), _page(80, 10)]
    result = run("search", "a", "--max-posts", "20", "--page-size", "10",
                 "--expand", "refs", reply=pages)  # fmt: skip
    assert len(result["posts"]) == 20
    # Settled once: the second page does not repeat the refused request.
    assert len(run.requests) == 3
    assert "tweet.fields" not in run.params(1)
    fields = run.params(1)["post.fields"].split(",")
    assert "note_post" in fields and "author_id" not in fields
    assert run.params(1)["expansions"] == "referenced_posts"


def test_an_unrelated_400_is_not_retried(run: Harness) -> None:
    refusal = httpx.Response(400, json={"detail": "Invalid query"})
    assert "Invalid query" in run("search", "a", reply=[refusal])["error"]["message"]
    assert len(run.requests) == 1


# ── spend ───────────────────────────────────────────────────────────────────


def test_nothing_billable_is_expanded_by_default(run: Harness) -> None:
    result = run("search", "a", reply=[_page(90, 10)])
    assert "expansions" not in run.params()
    assert result["cost"]["estimated_usd"] == pytest.approx(0.05)


@pytest.mark.parametrize(
    ("argv", "sizes"),
    [
        (["--max-posts", "10"], [10]),
        (["--max-posts", "107"], [97, 10]),
        (["--max-posts", "250"], [100, 100, 50]),
        (["--max-posts", "25", "--page-size", "10"], [10, 10]),
        (["--max-posts", "600", "--archive"], [500, 100]),
    ],
)
def test_max_posts_is_never_exceeded(run: Harness, argv: list[str], sizes: list[int]) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        size = int(request.url.params["max_results"])
        return httpx.Response(200, json=_page(100_000 - 1000 * len(run.requests), size, "more"))

    result = run("search", "a", *argv, reply=reply)
    assert [int(r.url.params["max_results"]) for r in run.requests] == sizes
    assert len(result["posts"]) == sum(sizes)
    assert result["stopped"] == "max_posts"
    assert result["next_token"] == "more"


@pytest.mark.parametrize(
    "argv", [["search", "a", "--max-posts", "9"], ["user", "ann", "--max-posts", "4"]]
)
def test_a_ceiling_below_what_x_bills_is_refused_for_free(run: Harness, argv: list[str]) -> None:
    result = run(*argv)
    assert result["ok"] is False and not run.requests
    assert "at least" in result["error"]["message"]


def test_max_cost_refuses_before_the_first_request(run: Harness) -> None:
    argv = ["search", "a", "--max-posts", "20", "--max-cost", "0.10"]
    assert run(*argv, reply=[_page(90, 10)])["ok"] is True
    result = run(*argv, "--expand", "author")
    assert result["ok"] is False and not run.requests
    assert "--max-cost" in result["error"]["message"]


def test_max_cost_covers_the_handle_lookup(run: Harness) -> None:
    result = run("user", "ann", "--max-posts", "10", "--max-cost", "0.05")
    assert result["ok"] is False and not run.requests


def test_dry_run_prices_the_call_without_a_key_or_a_request(
    run: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("X_API_KEY")
    result = run("user", "@ann", "--max-posts", "20", "--expand", "author", "--dry-run")
    assert result["ok"] is True and not run.requests
    assert result["worst_case_usd"] == pytest.approx(20 * 0.015 + 0.010)


def test_max_pages_and_empty_pages_stop_the_loop(run: Harness) -> None:
    argv = ["search", "a", "--max-posts", "50", "--page-size", "10", "--max-pages", "2"]
    result = run(*argv, reply=lambda _: httpx.Response(200, json=_page(90, 10, "n")))
    assert result["stopped"] == "max_pages" and len(run.requests) == 2
    empty = {"meta": {"result_count": 0, "next_token": "n"}}
    result = run("search", "a", reply=lambda _: httpx.Response(200, json=empty))
    assert result["stopped"] == "max_pages" and len(run.requests) < 10


def test_posts_already_paid_for_survive_a_later_failure(run: Harness) -> None:
    limited = httpx.Response(429, headers={"x-rate-limit-reset": "1798000000"}, json={})
    result = run("search", "a", "--max-posts", "20", "--page-size", "10",
                 reply=[_page(90, 10, "resume"), limited])  # fmt: skip
    assert run.code == 1 and result["ok"] is False
    assert len(result["posts"]) == 10
    assert result["next_token"] == "resume"
    assert result["error"]["status"] == 429
    assert result["error"]["reset_at"] == "2026-12-23T04:26:40Z"


def test_a_server_error_is_retried(run: Harness) -> None:
    replies = [httpx.Response(503), httpx.ConnectError("down"), {"data": [_post(20)]}]
    assert run("post", "20", reply=replies)["ok"] is True
    assert run.sleeps == [1.0, 2.0]


# ── time and paging ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "sent"),
    [
        ("2026-12-20", "2026-12-20T00:00:00Z"),
        ("2026-12-20T08:30:00+07:00", "2026-12-20T01:30:00Z"),
        ("2026-12-20T08:30:00Z", "2026-12-20T08:30:00Z"),
        ("1797768000", "2026-12-20T12:00:00Z"),
        ("1797768000000", "2026-12-20T12:00:00Z"),
        ("24h", "2026-12-21T12:00:00Z"),
        # Exactly 7 days would be out of range by the time X reads it.
        ("7d", "2026-12-15T12:01:00Z"),
    ],
)
def test_start_time_formats(run: Harness, value: str, sent: str) -> None:
    run("search", "a", "--start-time", value, reply=[_page(90, 10)])
    assert run.params()["start_time"] == sent


@pytest.mark.parametrize(
    "argv",
    [
        ["--start-time", "yesterday"],
        ["--start-time", "20261220"],
        ["--start-time", "2027-01-01"],
        ["--start-time", "1h", "--end-time", "2h"],
        ["--start-time", "8d"],
        ["--start-time", "1h", "--since-id", "5"],
        ["--end-time", "1h", "--until-id", "5"],
    ],
)
def test_a_bad_window_fails_before_the_request(run: Harness, argv: list[str]) -> None:
    assert run("search", "a", *argv)["ok"] is False
    assert not run.requests


def test_an_end_time_of_now_is_left_to_x(run: Harness) -> None:
    run("search", "a", "--start-time", "2h", "--end-time", "2026-12-23", reply=[_page(90, 10)])
    assert "end_time" not in run.params()


def test_archive_search_reaches_back_and_paces_itself(run: Harness) -> None:
    run("search", "a", "--archive", "--start-time", "2020-01-01", "--end-time", "2020-02-01",
        "--max-posts", "20", "--page-size", "10",
        reply=[_page(90, 10, "n"), _page(80, 10)])  # fmt: skip
    assert run.requests[0].url.path == "/2/tweets/search/all"
    assert run.params()["end_time"] == "2020-02-01T00:00:00Z"
    assert run.params(1)["next_token"] == "n"
    assert run.sleeps == [1.1]


def test_newest_and_oldest_ids_are_compared_as_numbers(run: Harness) -> None:
    result = run("search", "a", reply=[{"data": [_post(1000), _post(999)]}])
    assert (result["newest_id"], result["oldest_id"]) == ("1000", "999")


# ── commands ────────────────────────────────────────────────────────────────


def test_filters_do_not_split_an_or_query(run: Harness) -> None:
    run("search", "cat OR dog", "--exclude", "retweets,replies", "--lang", "vi",
        "--sort", "relevancy", reply=[_page(90, 10)])  # fmt: skip
    assert run.params()["query"] == "(cat OR dog) -is:retweet -is:reply lang:vi"
    assert run.params()["sort_order"] == "relevancy"


def test_user_resolves_the_handle_then_reads_the_timeline(run: Harness) -> None:
    user = {"id": "7", "username": "Ann", "name": "Ann B"}
    result = run("user", "https://x.com/ann", "--exclude", "replies", "--since-id",
                 "https://x.com/ann/status/50", "--start-time", "2026-01-01",
                 reply=[{"data": user}, _page(90, 10)])  # fmt: skip
    assert [r.url.path for r in run.requests] == [
        "/2/users/by/username/ann",
        "/2/users/7/tweets",
    ]
    sent = run.params(1)
    assert (sent["exclude"], sent["since_id"]) == ("replies", "50")
    assert sent["start_time"] == "2026-01-01T00:00:00Z"
    assert result["posts"][0]["url"] == "https://x.com/Ann/status/90"
    assert result["cost"]["estimated_usd"] == pytest.approx(0.06)


def test_mentions_keep_their_own_authors(run: Harness) -> None:
    result = run("mentions", "--user-id", "1", reply=[_page(90, 5)])
    assert run.requests[0].url.path == "/2/users/1/mentions"
    assert result["posts"][0]["author"] == {"id": "7"}


def test_an_unknown_handle_is_an_error(run: Harness) -> None:
    result = run("user", "ghost", reply=[{"errors": [{"title": "Not Found Error"}]}])
    assert "@ghost" in result["error"]["message"]


def test_thread_climbs_to_the_root_and_reads_in_order(run: Harness) -> None:
    created = {"created_at": "2026-12-21T00:00:00.000Z"}
    reply = _post(25, author_id="9", conversation_id="20", **created)
    root = _post(20, conversation_id="20", **created)
    result = run("thread", "25", "--author-only",
                 reply=[{"data": [reply]}, {"data": [root]}, _page(30, 3)])  # fmt: skip
    assert run.params(2)["query"] == "conversation_id:20 from:7"
    assert result["root"]["id"] == "20"
    assert [post["id"] for post in result["posts"]] == ["28", "29", "30"]
    assert "notes" not in result


def test_an_old_thread_warns_and_keeps_the_root_when_search_fails(run: Harness) -> None:
    root = _post(20, conversation_id="20", created_at="2026-01-01T00:00:00.000Z")
    result = run("thread", "20", reply=[{"data": [root]}, httpx.Response(403, json={})])
    assert run.code == 1
    assert result["root"]["text"] == "post 20"
    assert result["error"]["status"] == 403
    assert "--archive" in result["notes"][0]


def test_quotes_and_list_use_their_own_endpoints(run: Harness) -> None:
    run("quotes", "20", "--exclude", "replies", reply=[_page(90, 10)])
    assert run.requests[0].url.path == "/2/tweets/20/quote_tweets"
    assert run.params()["exclude"] == "replies"
    run("list", "https://x.com/i/lists/84", "--max-posts", "2", "--next-token", "t",
        reply=[_page(90, 2)])  # fmt: skip
    assert run.requests[0].url.path == "/2/lists/84/tweets"
    assert (run.params()["max_results"], run.params()["pagination_token"]) == ("2", "t")


@pytest.mark.parametrize("name", ["tweet_count", "post_count"])
def test_count_is_billed_per_request(run: Harness, name: str) -> None:
    rows = [{"start": "b", "end": "c", name: 2}, {"start": "a", "end": "b", name: 3}]
    result = run("count", "a", reply=[{"data": rows, "meta": {"next_token": "n"}}])
    assert (result["total"], result["complete"], result["next_token"]) == (5, False, "n")
    assert [bucket["start"] for bucket in result["buckets"]] == ["a", "b"]
    assert result["cost"]["estimated_usd"] == pytest.approx(0.005)


def test_users_and_usage(run: Harness) -> None:
    users = [{"id": "7", "username": "ann"}, {"id": "8", "username": "bob"}]
    result = run("users", "@ann", "bob", reply=[{"data": users}])
    assert run.params()["usernames"] == "ann,bob"
    assert result["cost"]["estimated_usd"] == pytest.approx(0.02)
    result = run("usage", "--days", "30", reply=[{"data": {"project_usage": "12"}}])
    assert result["usage"] == {"project_usage": "12"}
    assert run.params()["days"] == "30"


def test_partly_missing_posts_are_reported(run: Harness) -> None:
    missing = {"resource_id": "21", "title": "Not Found Error", "detail": "No such post"}
    result = run("post", "20", "21", reply=[{"data": [_post(20)], "errors": [missing]}])
    assert result["ok"] is True and result["errors"] == [missing]
    result = run("post", "21", reply=[{"errors": [missing]}])
    assert result["ok"] is False and result["error"]["message"] == "No such post"


# ── input and output ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value",
    [
        "20",
        "https://x.com/u/status/20",
        "https://twitter.com/u/status/20?s=46&t=abc",
        "x.com/i/web/status/20",
        "https://mobile.x.com/u/status/20/photo/1",
        "https://www.x.com/u/article/20",
    ],
)
def test_post_links(x_api: ModuleType, value: str) -> None:
    assert x_api.parse_post_id(value) == "20"


@pytest.mark.parametrize(
    "value",
    [
        "https://evil.example/u/status/20",
        "https://x.com.evil.example/u/status/20",
        "https://x.com/i/article/20",
        "https://x.com/u",
        "20/../../users",
        "",
    ],
)
def test_other_links_are_refused(run: Harness, value: str) -> None:
    assert run("post", value)["ok"] is False
    assert not run.requests


def test_out_writes_everything_and_prints_a_summary(run: Harness, tmp_path: Path) -> None:
    out = tmp_path / "posts.json"
    text = "日本語 cổ phiếu"
    result = run("post", "20", "--out", str(out), reply=[{"data": [_post(20, text=text)]}])
    assert "posts" not in result and result["posts_count"] == 1
    assert result["saved_to"] == str(out)
    assert json.loads(out.read_text(encoding="utf-8"))["posts"][0]["text"] == text


def test_a_missing_out_directory_is_found_before_paying(run: Harness, tmp_path: Path) -> None:
    assert run("post", "20", "--out", str(tmp_path / "no" / "x.json"))["ok"] is False
    assert not run.requests


def test_extra_fields_and_raw(run: Harness) -> None:
    post = _post(20, geo={"place_id": "p"})
    result = run("post", "20", "--fields", "geo", "--raw", reply=[{"data": [post]}])
    assert "geo" in run.params()["tweet.fields"].split(",")
    assert result["posts"][0]["extra"] == {"geo": {"place_id": "p"}}
    assert result["posts"][0]["raw"] == post
