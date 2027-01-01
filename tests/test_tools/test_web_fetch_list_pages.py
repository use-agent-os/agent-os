"""web_fetch on a page that is a list of links, with no article in it.

Readability finds nothing to keep on such a page and its empty summary turns
into a lone newline. That used to count as content, so the front page of a
news site came back as a 200 with no text and no error.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.tools.builtin import web_fetch as wf

_URL = "https://news.example.com/"


@pytest.fixture
def sandbox_off(tmp_path: Path) -> Any:
    configure_runtime(
        SandboxSettings(sandbox=False, security_grading=False, allow_legacy_mode=True),
        workspace=tmp_path,
    )
    wf._cache.clear()
    yield
    wf._cache.clear()
    reset_runtime()


def _serve(monkeypatch: pytest.MonkeyPatch, page: str) -> None:
    real_async_client = httpx.AsyncClient

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/html; charset=utf-8"}, content=page.encode()
        )

    def fake_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs.pop("transport", None)
        return real_async_client(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(
        "socket.getaddrinfo", lambda *_a, **_k: [(2, 1, 6, "", ("93.184.216.34", 0))]
    )
    monkeypatch.setattr(wf.httpx, "AsyncClient", fake_async_client)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("extract_mode", ["markdown", "text"])
async def test_a_page_of_links_returns_its_links(
    monkeypatch: pytest.MonkeyPatch, sandbox_off: Any, extract_mode: str
) -> None:
    links = "".join(f"<li><a href='/p{n}'>Story {n} headline</a></li>" for n in range(30))
    _serve(
        monkeypatch,
        f"<html><head><title>News</title></head><body><ul>{links}</ul></body></html>",
    )

    result = json.loads(await wf.web_fetch(url=_URL, extract_mode=extract_mode))

    assert result["status"] == 200
    assert "Story 0 headline" in result["text"]
    assert "Story 29 headline" in result["text"]
    assert result["extractor"] == "html2text"
    assert result["title"] == "News"


@pytest.mark.asyncio
async def test_an_article_still_comes_from_readability(
    monkeypatch: pytest.MonkeyPatch, sandbox_off: Any
) -> None:
    article = "<p>" + "A sentence of the article, with a comma. " * 30 + "</p>"
    _serve(monkeypatch, f"<html><head><title>Post</title></head><body>{article}</body></html>")

    result = json.loads(await wf.web_fetch(url=_URL))

    assert result["extractor"] == "readability"
    assert "A sentence of the article" in result["text"]
