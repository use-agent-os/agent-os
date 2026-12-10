"""Turn gateway attachments into the shapes an ACP prompt carries.

The gateway hands a turn its attachments as material refs (``kind:
attachment_ref``, the bytes on disk under the media root) or inline payloads
(``type`` is the MIME type, ``data`` base64). The ACP runtime builds prompt
blocks from a smaller vocabulary (:func:`agentos.acp.runtime._attachment_blocks`):

- ``{"type": "image", "data": <b64>, "mime_type": ...}`` -> an image block;
- ``{"type": "file", "path": ..., "name": ..., "mime_type": ...}`` -> a
  ``resource_link`` to a file the harness can read;
- ``{"type": "text", "text": ...}`` -> a text block.

Images every harness takes inline. Any other file is written out under
``<media_root>/acp-attachments/<sha256>/<name>`` -- its own name and
extension, so the harness's file tools know what it is (a material ref is
stored under its hash alone) -- and linked. An item already in the ACP
vocabulary passes through; an image named by ``path`` is read in.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import mimetypes
import re
from pathlib import Path
from typing import Any

import structlog

from agentos.attachment_refs import (
    is_attachment_ref,
    transcript_material_path,
    truncate_filename,
)

_log = structlog.get_logger("agentos.acp.attachments")

#: Image types the ACP image block is meant for (and every harness reads).
INLINE_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
#: An image bigger than this goes as a file link instead of inline base64.
MAX_INLINE_IMAGE_BYTES = 10 * 1024 * 1024
#: Directory under the media root that holds the named copies.
ACP_ATTACHMENT_DIR = "acp-attachments"
_ACP_KINDS = frozenset({"image", "text", "file", "resource_link", "link"})
_MAX_NAME = 120
_UNSAFE_NAME = re.compile(r"[^\w.\- ()\[\]+@,]")


def _mime_of(att: dict[str, Any]) -> str | None:
    for key in ("mime_type", "mimeType", "mime", "media_type", "type"):
        value = att.get(key)
        if isinstance(value, str) and "/" in value:
            return value.lower()
    return None


def _safe_name(name: Any, mime: str | None) -> str:
    raw = Path(str(name)).name if isinstance(name, str) and name.strip() else ""
    cleaned = _UNSAFE_NAME.sub("_", raw).strip(" .")
    if not cleaned:
        ext = (mimetypes.guess_extension(mime) if mime else None) or ""
        cleaned = f"attachment{ext}"
    return truncate_filename(cleaned, _MAX_NAME)


def _named_copy(media_root: Path, payload: bytes, name: str) -> Path:
    sha = hashlib.sha256(payload).hexdigest()
    target = media_root / ACP_ATTACHMENT_DIR / sha / name
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")
        tmp.write_bytes(payload)
        tmp.replace(target)
    return target


def _image(payload: bytes, mime: str, name: str) -> dict[str, Any]:
    return {
        "type": "image",
        "data": base64.b64encode(payload).decode("ascii"),
        "mime_type": mime,
        "name": name,
    }


def _from_bytes(
    payload: bytes, mime: str | None, name: str, media_root: Path | None
) -> dict[str, Any] | None:
    if mime in INLINE_IMAGE_TYPES and len(payload) <= MAX_INLINE_IMAGE_BYTES:
        return _image(payload, mime, name)
    if media_root is None:
        return None
    path = _named_copy(media_root, payload, name)
    return {"type": "file", "path": str(path), "name": name, "mime_type": mime}


def _material_bytes(att: dict[str, Any], media_root: Path | None) -> bytes | None:
    path = att.get("_material_path")
    if not (isinstance(path, str) and path):
        scope = att.get("scope")
        sha = att.get("sha256") or att.get("material_id")
        if media_root is None or not isinstance(scope, str) or not isinstance(sha, str):
            return None
        try:
            path = str(transcript_material_path(media_root, scope, sha))
        except ValueError:
            return None
    try:
        return Path(path).read_bytes()
    except OSError:
        return None


def _unavailable(name: str) -> dict[str, Any]:
    return {"type": "text", "text": f"[attachment unavailable: {name}]"}


def _convert(att: dict[str, Any], media_root: Path | None) -> dict[str, Any] | None:
    mime = _mime_of(att)
    name = _safe_name(att.get("name") or att.get("filename"), mime)
    kind = str(att.get("type") or "").lower()

    if is_attachment_ref(att):
        payload = _material_bytes(att, media_root)
        if payload is None:
            _log.warning("acp.attachments.material_missing", name=name)
            return _unavailable(name)
        return _from_bytes(payload, mime, name, media_root) or _unavailable(name)

    if kind in _ACP_KINDS:
        if kind == "image" and not att.get("data") and att.get("path"):
            path = Path(str(att["path"])).expanduser()
            try:
                payload = path.read_bytes()
            except OSError:
                return _unavailable(name)
            image_mime = mime or mimetypes.guess_type(path.name)[0]
            if image_mime in INLINE_IMAGE_TYPES and len(payload) <= MAX_INLINE_IMAGE_BYTES:
                return _image(payload, image_mime, path.name)
            return {"type": "file", "path": str(path), "name": path.name, "mime_type": image_mime}
        return att

    data = att.get("data")
    if isinstance(data, (bytes, bytearray)):
        payload = bytes(data)
    elif isinstance(data, str) and data:
        try:
            payload = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            _log.warning("acp.attachments.bad_base64", name=name)
            return _unavailable(name)
    else:
        file_path = att.get("path")
        if isinstance(file_path, str) and file_path:
            return {"type": "file", "path": file_path, "name": name, "mime_type": mime}
        return None
    return _from_bytes(payload, mime, name, media_root) or _unavailable(name)


def acp_attachments(
    attachments: list[dict[str, Any]] | None, *, media_root: Path | None
) -> list[dict[str, Any]]:
    """Return *attachments* in the ACP runtime's vocabulary (see the module doc).

    An item that cannot be read becomes a short text note, so the harness
    learns a file was meant for it instead of the attachment vanishing.
    """
    out: list[dict[str, Any]] = []
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        try:
            converted = _convert(att, media_root)
        except OSError:
            _log.warning("acp.attachments.write_failed", exc_info=True)
            converted = _unavailable(_safe_name(att.get("name"), _mime_of(att)))
        if converted is not None:
            out.append(converted)
    return out
