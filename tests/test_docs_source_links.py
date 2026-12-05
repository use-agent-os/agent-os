from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
HTTP_API_DOC = REPO_ROOT / "docs" / "http-api.md"
GITHUB_BLOB_MAIN = "https://github.com/use-agent-os/agent-os/blob/main/"

LINK_TARGET = re.compile(r"\]\(([^)\s]+)\)")


def _link_targets(text: str) -> list[str]:
    return LINK_TARGET.findall(text)


def test_http_api_doc_has_no_relative_source_links() -> None:
    # The docs site only rewrites relative ``.md`` links, so a relative link to
    # a source file 404s there. Source links must be absolute GitHub URLs.
    relative_source = [
        target
        for target in _link_targets(HTTP_API_DOC.read_text(encoding="utf-8"))
        if target.startswith("../src/")
    ]
    assert relative_source == []


def test_http_api_doc_github_source_links_point_at_existing_files() -> None:
    source_links = [
        target
        for target in _link_targets(HTTP_API_DOC.read_text(encoding="utf-8"))
        if target.startswith(GITHUB_BLOB_MAIN + "src/")
    ]
    assert {link.removeprefix(GITHUB_BLOB_MAIN) for link in source_links} >= {
        "src/agentos/gateway/http_rpc.py",
        "src/agentos/gateway/app.py",
    }
    for link in source_links:
        path = link.removeprefix(GITHUB_BLOB_MAIN).split("#", 1)[0]
        assert (REPO_ROOT / path).is_file(), link
