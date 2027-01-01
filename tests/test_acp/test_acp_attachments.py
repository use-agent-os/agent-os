"""Gateway attachment shapes -> ACP prompt items (``agentos.acp.attachments``)."""

from __future__ import annotations

import base64
import os
import stat
import time
from pathlib import Path

import pytest
from acp_s_fakes import unblock_fifo_after

from agentos.acp import attachments as acp_att
from agentos.acp.attachments import (
    MAX_INLINE_IMAGE_BYTES,
    SNAPSHOT_KEY,
    acp_attachments,
    read_regular_file,
    remove_session_copies,
    write_snapshot,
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


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this platform")
def test_a_fifo_is_refused_without_waiting_for_a_writer(tmp_path: Path) -> None:
    fifo = tmp_path / "pic.png"
    os.mkfifo(fifo)
    done = unblock_fifo_after(fifo, 3)
    started = time.monotonic()
    try:
        assert read_regular_file(fifo, MAX_INLINE_IMAGE_BYTES) is None
    finally:
        done.set()
    assert time.monotonic() - started < 1


@pytest.mark.skipif(not Path("/dev/zero").exists(), reason="no /dev/zero on this platform")
def test_a_device_is_refused() -> None:
    started = time.monotonic()
    assert read_regular_file("/dev/zero", MAX_INLINE_IMAGE_BYTES) is None
    assert time.monotonic() - started < 1


def test_a_snapshot_is_private_and_read_back_from_its_session(tmp_path: Path) -> None:
    name = write_snapshot(tmp_path, "sid-1", PNG)
    path = tmp_path / "acp-attachments" / "sid-1" / "spawn" / name
    assert path.read_bytes() == PNG
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    item = {"type": "image/png", "name": "a.png", SNAPSHOT_KEY: name}
    [image] = acp_attachments([item], media_root=tmp_path, session_id="sid-1")
    assert image["type"] == "image" and base64.b64decode(image["data"]) == PNG
    # Another session's turn does not find it.
    [note] = acp_attachments([item], media_root=tmp_path, session_id="sid-2")
    assert note == {"type": "text", "text": "[attachment unavailable: a.png]"}


def test_the_owner_of_a_snapshot_is_the_state_dir_on_one_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = acp_att.snapshot_owner(tmp_path / "a" / "state")
    assert mine == acp_att.snapshot_owner(tmp_path / "a" / "x" / ".." / "state")
    assert mine != acp_att.snapshot_owner(tmp_path / "b" / "state")
    # Two containers can have the same path.
    monkeypatch.setattr(acp_att.socket, "gethostname", lambda: "another-host")
    assert mine != acp_att.snapshot_owner(tmp_path / "a" / "state")


@pytest.mark.parametrize(
    "ref",
    ["../../../outside.png", "/etc/passwd", "linked"],
    ids=["relative escape", "absolute path", "link out of the directory"],
)
def test_a_snapshot_reference_outside_the_copy_dir_is_refused(tmp_path: Path, ref: str) -> None:
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG)
    folder = tmp_path / "acp-attachments" / "sid-1" / "spawn"
    folder.mkdir(parents=True)
    if ref == "linked":
        ref = "0" * 32
        (folder / ref).symlink_to(outside)
    item = {"type": "image/png", "name": "a.png", SNAPSHOT_KEY: ref}
    assert acp_attachments([item], media_root=tmp_path, session_id="sid-1") == [
        {"type": "text", "text": "[attachment unavailable: a.png]"}
    ]


def test_inline_data_past_the_turn_budget_becomes_a_note(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(acp_att, "MAX_TURN_ATTACHMENT_BYTES", len(PNG) + 10)
    first = {"type": "image/png", "name": "a.png", "data": _b64(PNG)}
    second = {"type": "image", "name": "b.png", "data": _b64(PNG), "mime_type": "image/png"}
    third = {"type": "image/png", "name": "c.png", "data": _b64(PNG)}
    out = acp_attachments([first, second, third], media_root=tmp_path)
    assert out[0]["type"] == "image"
    assert out[1:] == [
        {"type": "text", "text": "[attachment unavailable: b.png]"},
        {"type": "text", "text": "[attachment unavailable: c.png]"},
    ]


def test_a_snapshot_is_read_once(tmp_path: Path) -> None:
    held_before = acp_att.held_snapshot_bytes()
    name = write_snapshot(tmp_path, "sid-1", PNG)
    assert acp_att.held_snapshot_bytes() == held_before + len(PNG)
    item = {"type": "image/png", "name": "a.png", SNAPSHOT_KEY: name}
    [image] = acp_attachments([item], media_root=tmp_path, session_id="sid-1")
    assert image["type"] == "image"
    assert list((tmp_path / "acp-attachments" / "sid-1" / "spawn").iterdir()) == []
    assert acp_att.held_snapshot_bytes() == held_before
    [note] = acp_attachments([item], media_root=tmp_path, session_id="sid-1")
    assert note == {"type": "text", "text": "[attachment unavailable: a.png]"}


def test_discarding_removes_only_unread_snapshots_the_gateway_wrote(tmp_path: Path) -> None:
    held_before = acp_att.held_snapshot_bytes()
    folder = tmp_path / "acp-attachments" / "sid-1" / "spawn"
    name = write_snapshot(tmp_path, "sid-1", PNG)
    other = folder / ("0" * 32)
    other.write_bytes(PNG)
    acp_att.discard_snapshots([{SNAPSHOT_KEY: name}, {SNAPSHOT_KEY: other.name}, "x", None])
    assert list(folder.iterdir()) == [other]
    assert acp_att.held_snapshot_bytes() == held_before


def test_snapshots_past_the_gateway_cap_are_not_written(tmp_path: Path, monkeypatch) -> None:
    held_before = acp_att.held_snapshot_bytes()
    monkeypatch.setattr(acp_att, "MAX_HELD_SNAPSHOT_BYTES", held_before + len(PNG) + 1)
    first = write_snapshot(tmp_path, "sid-1", PNG)
    with pytest.raises(acp_att.SnapshotsFullError):
        write_snapshot(tmp_path, "sid-2", PNG)
    assert not (tmp_path / "acp-attachments" / "sid-2").exists()
    # Reading the first makes room again.
    acp_attachments(
        [{"type": "image/png", "name": "a.png", SNAPSHOT_KEY: first}],
        media_root=tmp_path,
        session_id="sid-1",
    )
    write_snapshot(tmp_path, "sid-2", PNG)
    acp_att.discard_snapshots(
        [
            {SNAPSHOT_KEY: p.name}
            for p in (tmp_path / "acp-attachments" / "sid-2" / "spawn").iterdir()
        ]
    )


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks on this platform")
def test_the_boot_sweep_deletes_leftover_snapshots_only_inside_the_media_dir(
    tmp_path: Path,
) -> None:
    media = tmp_path / "media"
    copies = media / "acp-attachments"
    leftover = copies / "sid-1" / "spawn" / ("a" * 32)
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(PNG)
    named_copy = copies / "sid-1" / ("b" * 64) / "spec.pdf"
    named_copy.parent.mkdir(parents=True)
    named_copy.write_bytes(b"%PDF")
    outside = tmp_path / "outside"
    (outside / "spawn").mkdir(parents=True)
    kept = outside / "spawn" / ("c" * 32)
    kept.write_bytes(PNG)
    target = outside / "target.png"
    target.write_bytes(PNG)
    # A session dir that is a link, a spawn dir that is a link, a snapshot that is a link.
    (copies / "sid-2").symlink_to(outside, target_is_directory=True)
    (copies / "sid-3").mkdir()
    (copies / "sid-3" / "spawn").symlink_to(outside / "spawn", target_is_directory=True)
    link = copies / "sid-4" / "spawn" / ("d" * 32)
    link.parent.mkdir(parents=True)
    link.symlink_to(target)

    assert acp_att.sweep_spawn_snapshots(media) == 2
    assert not leftover.exists() and not leftover.parent.exists()
    assert not link.is_symlink() and target.read_bytes() == PNG
    assert kept.read_bytes() == PNG
    assert named_copy.read_bytes() == b"%PDF"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks on this platform")
def test_the_boot_sweep_skips_an_attachment_dir_that_is_a_link(tmp_path: Path) -> None:
    outside = tmp_path / "outside" / "sid-1" / "spawn"
    outside.mkdir(parents=True)
    (outside / ("a" * 32)).write_bytes(PNG)
    media = tmp_path / "media"
    media.mkdir()
    (media / "acp-attachments").symlink_to(tmp_path / "outside", target_is_directory=True)
    assert acp_att.sweep_spawn_snapshots(media) == 0
    assert (outside / ("a" * 32)).read_bytes() == PNG
    # No media dir at all is fine too.
    assert acp_att.sweep_spawn_snapshots(tmp_path / "missing") == 0


def test_the_boot_sweep_leaves_files_without_snapshot_names(tmp_path: Path) -> None:
    folder = tmp_path / "acp-attachments" / "sid-1" / "spawn"
    folder.mkdir(parents=True)
    leftover = folder / ("a" * 32)
    leftover.write_bytes(PNG)
    # Not names write_snapshot mints: too short, too long, uppercase, non-hex,
    # and an ordinary file someone else put there.
    kept = [folder / name for name in ("a" * 31, "a" * 33, "A" * 32, "g" * 32, "notes.txt")]
    for path in kept:
        path.write_bytes(PNG)
    subdir = folder / ("b" * 32)
    subdir.mkdir()

    assert acp_att.sweep_spawn_snapshots(tmp_path) == 1
    assert not leftover.exists()
    assert all(path.read_bytes() == PNG for path in kept)
    assert subdir.is_dir()
    # The folder stays while anything the sweep may not delete is in it.
    assert folder.is_dir()
