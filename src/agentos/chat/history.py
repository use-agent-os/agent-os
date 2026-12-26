"""Chat transcript normalization shared by frontends."""

from __future__ import annotations

import json
import re
from typing import Any

from agentos.artifacts import artifact_payload, strip_artifact_markers_from_text
from agentos.chat.display_text import strip_assistant_text


def transcript_entries_to_chat_messages(
    entries: list[object],
    *,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    selected = entries[-limit:] if limit is not None else entries
    messages: list[dict[str, Any]] = []
    for entry in selected:
        content = getattr(entry, "content", "") or ""
        attachments = None
        artifacts = None
        if content and content.startswith("{"):
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict) and "text" in parsed:
                    display_text = parsed.get("display_text")
                    content = display_text if isinstance(display_text, str) else parsed["text"]
                    attachments = parsed.get("attachments")
                    parsed_artifacts = parsed.get("artifacts")
                    if isinstance(parsed_artifacts, list):
                        artifacts = [
                            artifact_payload(item)
                            for item in parsed_artifacts
                            if isinstance(item, dict)
                        ]
                        if artifacts:
                            content = strip_artifact_markers_from_text(content)
            except (ValueError, KeyError):
                pass
        if content and content.lstrip().startswith("[ContentBlock"):
            texts = re.findall(
                r"ContentBlockText\(type='text', text='(.*?)'\)",
                content,
            )
            content = "\n".join(t.replace("\\n", "\n") for t in texts) if texts else ""
            if not content.strip():
                continue
        role = getattr(entry, "role", "unknown")
        if role == "assistant":
            # Display-clean, as the live stream is: every surface shows the
            # same text without re-implementing the strip.
            content = strip_assistant_text(content)
        msg: dict[str, Any] = {
            "id": getattr(entry, "message_id", None),
            "message_id": getattr(entry, "message_id", None),
            "role": role,
            "text": content,
            "timestamp": getattr(entry, "created_at", None),
            "provenance_kind": getattr(entry, "provenance_kind", None),
            "provenance_source_session_key": getattr(entry, "provenance_source_session_key", None),
            "provenance_source_tool": getattr(entry, "provenance_source_tool", None),
        }
        envelope = getattr(entry, "provenance_envelope", None)
        if isinstance(envelope, dict):
            msg["provenance_envelope"] = envelope
        # The ``chat.send`` key that produced this user row (#3869): the
        # client matches its optimistic message by it before falling
        # back to text. Absent on rows written without one.
        idempotency_key = getattr(entry, "idempotency_key", None)
        if isinstance(idempotency_key, str) and idempotency_key:
            msg["idempotency_key"] = idempotency_key
        transcript_id = getattr(entry, "id", None)
        if transcript_id is not None:
            msg["transcript_id"] = transcript_id
        # Cheap flag only — the reasoning body itself is served on demand by
        # ``chat.thinking`` so history pages don't balloon with thinking text.
        if getattr(entry, "reasoning_content", None):
            msg["has_thinking"] = True
        if attachments:
            msg["attachments"] = attachments
        if artifacts:
            msg["artifacts"] = artifacts
        usage = getattr(entry, "turn_usage", None)
        if isinstance(usage, dict):
            msg["usage"] = usage
            model = usage.get("model") or usage.get("routed_model")
            if model:
                msg["model"] = model
            input_tokens = int(usage.get("input_tokens") or usage.get("inputTokens") or 0)
            output_tokens = int(usage.get("output_tokens") or usage.get("outputTokens") or 0)
            msg["input"] = input_tokens
            msg["output"] = output_tokens
            msg["input_tokens"] = input_tokens
            msg["output_tokens"] = output_tokens
            if usage.get("cost_usd") is not None:
                msg["cost_usd"] = float(usage.get("cost_usd") or 0.0)
        tool_calls = getattr(entry, "tool_calls", None)
        if tool_calls:
            msg["tool_calls"] = (
                _clean_text_segments(tool_calls) if role == "assistant" else tool_calls
            )
        messages.append(msg)
    return messages


def _clean_text_segments(segments: Any) -> Any:
    """Strip the text segments of an interleaved assistant row, as its text is."""
    if not isinstance(segments, list):
        return segments
    cleaned: list[Any] = []
    for segment in segments:
        if (
            isinstance(segment, dict)
            and segment.get("type") == "text"
            and isinstance(segment.get("text"), str)
        ):
            segment = {**segment, "text": strip_assistant_text(segment["text"])}
        cleaned.append(segment)
    return cleaned
