"""Gateway attachment shapes -> ACP prompt items (``agentos.acp.attachments``)."""

from __future__ import annotations

import base64
from pathlib import Path

from agentos.acp.attachments import MAX_INLINE_IMAGE_BYTES, acp_attachments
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


def test_acp_shaped_items_pass_through_and_image_paths_are_read(tmp_path: Path) -> None:
    img = tmp_path / "p.png"
    img.write_bytes(PNG)
    text = {"type": "text", "text": "hello"}
    link = {"type": "file", "path": str(tmp_path / "doc.md"), "name": "doc.md"}
    out = acp_attachments(
        [text, link, {"type": "image", "path": str(img)}, "junk"],  # type: ignore[list-item]
        media_root=tmp_path,
    )
    assert out[0] == text and out[1] == link
    assert out[2]["type"] == "image" and out[2]["mime_type"] == "image/png"


def test_bad_base64_becomes_a_note(tmp_path: Path) -> None:
    assert acp_attachments(
        [{"type": "image/png", "name": "b.png", "data": "!!!"}], media_root=tmp_path
    ) == [{"type": "text", "text": "[attachment unavailable: b.png]"}]


def test_spawn_cap_matches_the_gateway_cap() -> None:
    from agentos.contracts.attachments import MAX_ATTACHMENTS
    from agentos.tools.builtin.acp_spawn import MAX_SPAWN_ATTACHMENTS

    assert MAX_SPAWN_ATTACHMENTS == MAX_ATTACHMENTS
