"""Gateway attachment shapes -> ACP prompt items (``agentos.acp.attachments``)."""

from __future__ import annotations

import base64
import os
from pathlib import Path

import pytest

from agentos.acp import attachments as acp_att
from agentos.acp.attachments import (
    MAX_INLINE_IMAGE_BYTES,
    acp_attachments,
    read_regular_file,
    remove_session_copies,
)
from agentos.acp.runtime import _attachment_blocks
from agentos.attachment_refs import make_attachment_ref, write_transcript_material

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def test_inline_image_payload_becomes_an_image_block(tmp_path: Path) -> None:
    [item] = acp_attachments(
        [{"type": "image/png", "name": "a.png", "data": _b64(PNG)}], media_root=tmp_path
    )
    assert item["type"] == "image" and item["mime_type"] == "image/png"
    [block] = _attachment_blocks([item])
    assert block.type == "image" and block.mime_type == "image/png"


def test_inline_text_payload_becomes_a_named_file_link(tmp_path: Path) -> None:
    [item] = acp_attachments(
        [{"type": "text/csv", "name": "rows.csv", "data": _b64(b"a,b\n1,2\n")}],
        media_root=tmp_path,
    )
    assert item["type"] == "file" and item["name"] == "rows.csv"
    assert Path(item["path"]).read_bytes() == b"a,b\n1,2\n"
    assert Path(item["path"]).is_relative_to(tmp_path / "acp-attachments")
    [block] = _attachment_blocks([item])
    assert block.type == "resource_link" and block.name == "rows.csv"
    assert block.uri == Path(item["path"]).resolve().as_uri()


def test_material_ref_image_is_read_from_disk(tmp_path: Path) -> None:
    sha, _p, _ = write_transcript_material(media_root=tmp_path, session_id="s1", payload=PNG)
    ref = make_attachment_ref(
        sha256=sha, name="x.png", mime="image/png", size=len(PNG), session_id="s1", source="t"
    )
    [item] = acp_attachments([ref], media_root=tmp_path)
    assert item["type"] == "image" and base64.b64decode(item["data"]) == PNG


def test_missing_material_becomes_a_note(tmp_path: Path) -> None:
    ref = make_attachment_ref(
        sha256="0" * 64,
        name="gone.pdf",
        mime="application/pdf",
        size=1,
        session_id="s1",
        source="t",
    )
    assert acp_attachments([ref], media_root=tmp_path) == [
        {"type": "text", "text": "[attachment unavailable: gone.pdf]"}
    ]


def test_oversized_image_goes_as_a_file(tmp_path: Path) -> None:
    big = PNG + b"\x00" * MAX_INLINE_IMAGE_BYTES
    [item] = acp_attachments(
        [{"type": "image/png", "name": "big.png", "data": _b64(big)}], media_root=tmp_path
    )
    assert item["type"] == "file" and item["name"] == "big.png"


def test_unsafe_names_are_flattened(tmp_path: Path) -> None:
    [item] = acp_attachments(
        [{"type": "application/pdf", "name": "../../etc/passwd", "data": _b64(b"%PDF")}],
        media_root=tmp_path,
    )
    assert item["name"] == "passwd"
    assert Path(item["path"]).is_relative_to(tmp_path / "acp-attachments")


def test_acp_shaped_items_pass_through_and_image_paths_are_linked_not_read(
    tmp_path: Path, monkeypatch
) -> None:
    img = tmp_path / "p.png"
    img.write_bytes(PNG)
    opened: list[str] = []
    real_open = os.open
    monkeypatch.setattr(
        os, "open", lambda path, *a, **k: opened.append(str(path)) or real_open(path, *a, **k)
    )
    text = {"type": "text", "text": "hello"}
    link = {"type": "file", "path": str(tmp_path / "doc.md"), "name": "doc.md"}
    out = acp_attachments(
        [text, link, {"type": "image", "path": str(img)}, "junk"],  # type: ignore[list-item]
        media_root=tmp_path,
    )
    assert out[0] == text and out[1] == link
    # Nothing here re-checks a path, so the gateway never opens it: the harness
    # gets a link it opens with its own permissions.
    assert out[2] == {"type": "file", "path": str(img), "name": "p.png", "mime_type": "image/png"}
    assert str(img) not in opened


def test_bad_base64_becomes_a_note(tmp_path: Path) -> None:
    assert acp_attachments(
        [{"type": "image/png", "name": "b.png", "data": "!!!"}], media_root=tmp_path
    ) == [{"type": "text", "text": "[attachment unavailable: b.png]"}]


def test_spawn_cap_matches_the_gateway_cap() -> None:
    from agentos.contracts.attachments import MAX_ATTACHMENTS
    from agentos.tools.builtin.acp_spawn import MAX_SPAWN_ATTACHMENTS

    assert MAX_SPAWN_ATTACHMENTS == MAX_ATTACHMENTS


def test_byte_caps_match_the_gateway_cap() -> None:
    from agentos.contracts.attachments import MAX_TOTAL_ATTACHMENT_BYTES
    from agentos.tools.builtin.acp_spawn import MAX_SPAWN_ATTACHMENT_BYTES

    assert acp_att.MAX_TURN_ATTACHMENT_BYTES == MAX_TOTAL_ATTACHMENT_BYTES
    assert MAX_SPAWN_ATTACHMENT_BYTES == MAX_TOTAL_ATTACHMENT_BYTES


def test_a_file_over_the_limit_is_never_read(tmp_path: Path, monkeypatch) -> None:
    big = tmp_path / "big.png"
    with open(big, "wb") as handle:
        handle.truncate(MAX_INLINE_IMAGE_BYTES + 1)
    reads: list[int] = []
    real_fdopen = os.fdopen
    monkeypatch.setattr(
        os, "fdopen", lambda fd, *a, **k: reads.append(fd) or real_fdopen(fd, *a, **k)
    )
    assert read_regular_file(big, MAX_INLINE_IMAGE_BYTES) is None
    assert reads == []
    assert read_regular_file(big, MAX_INLINE_IMAGE_BYTES + 1) is not None


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="no O_NOFOLLOW on this platform")
def test_a_link_is_not_followed(tmp_path: Path) -> None:
    target = tmp_path / "target.png"
    target.write_bytes(PNG)
    link = tmp_path / "link.png"
    link.symlink_to(target)
    assert read_regular_file(link, MAX_INLINE_IMAGE_BYTES) is None
    assert read_regular_file(target, MAX_INLINE_IMAGE_BYTES) == PNG


def test_a_material_ref_past_the_turn_budget_becomes_a_note(tmp_path: Path, monkeypatch) -> None:
    payload = b"%PDF-1.7\n" + b"x" * 64
    sha, _path, _ = write_transcript_material(media_root=tmp_path, session_id="s1", payload=payload)
    ref = make_attachment_ref(
        sha256=sha,
        name="a.pdf",
        mime="application/pdf",
        size=len(payload),
        session_id="s1",
        source="upload",
    )
    monkeypatch.setattr(acp_att, "MAX_TURN_ATTACHMENT_BYTES", len(payload) + 10)
    first, second = acp_attachments([ref, dict(ref, name="b.pdf")], media_root=tmp_path)
    assert first["type"] == "file"
    assert second == {"type": "text", "text": "[attachment unavailable: b.pdf]"}


def test_copies_live_under_their_session_and_go_with_it(tmp_path: Path) -> None:
    pdf = {"type": "application/pdf", "name": "a.pdf", "data": _b64(b"%PDF-1")}
    [mine] = acp_attachments([pdf], media_root=tmp_path, session_id="sid-1")
    [other] = acp_attachments([pdf], media_root=tmp_path, session_id="sid-2")
    assert Path(mine["path"]).is_relative_to(tmp_path / "acp-attachments" / "sid-1")
    remove_session_copies(tmp_path, "sid-1")
    assert not Path(mine["path"]).exists()
    assert Path(other["path"]).exists()
    # An id that is not one path segment names no directory to remove.
    remove_session_copies(tmp_path, "..")
    remove_session_copies(tmp_path, "../acp-attachments")
    assert Path(other["path"]).exists()
