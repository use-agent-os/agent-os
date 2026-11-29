"""Turn AgentOS messages into what a CLI is given: prompt text and tool results.

A CLI keeps its own conversation, so a run sends only what its native
session has not seen. For a resumed session that is the new user message;
for a new one it is a bounded rendering of the transcript followed by the
new message.
"""

from __future__ import annotations

import json
from typing import Any

from agentos.execution_status import derive_is_error
from agentos.provider.types import (
    ContentBlockDocument,
    ContentBlockImage,
    ContentBlockText,
    ContentBlockToolResult,
    ContentBlockToolUse,
    Message,
)

from ._util import as_dict
from .tool_bridge import BridgeResult

CONTINUE_PROMPT = "Continue the conversation from where it left off."
_TOOL_RESULT_CHARS = 1500
_TOOL_ARGS_CHARS = 400
_MESSAGE_CHARS = 6000

Attachment = ContentBlockImage | ContentBlockDocument


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"... [{len(text) - limit} more characters]"


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for item in content if isinstance(content, list) else [content]:
        if isinstance(item, dict):
            if item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            else:
                parts.append(f"[{item.get('type') or 'content'}]")
        elif isinstance(item, ContentBlockText):
            parts.append(item.text)
        else:
            parts.append(f"[{getattr(item, 'type', 'content')}]")
    return "\n".join(parts)


def _render_message(message: Message, tool_names: dict[str, str]) -> str:
    """One history entry; ``tool_names`` maps tool-use ids seen so far."""
    if isinstance(message.content, str):
        body = _clip(message.content, _MESSAGE_CHARS)
        return f"[{message.role}]\n{body}" if body.strip() else ""
    lines: list[str] = []
    for block in message.content:
        if isinstance(block, ContentBlockText):
            if block.text.strip():
                lines.append(_clip(block.text, _MESSAGE_CHARS))
        elif isinstance(block, ContentBlockToolUse):
            tool_names[block.id] = block.name
            args = _clip(json.dumps(block.input, ensure_ascii=False), _TOOL_ARGS_CHARS)
            lines.append(f"[called tool `{block.name}` with {args}]")
        elif isinstance(block, ContentBlockToolResult):
            name = tool_names.get(block.tool_use_id, "tool")
            label = "error from" if _is_error(block) else "result of"
            body = _clip(_result_text(block.content), _TOOL_RESULT_CHARS)
            lines.append(f"[{label} `{name}`]\n{body}")
        elif isinstance(block, ContentBlockImage):
            lines.append("[image]")
        elif isinstance(block, ContentBlockDocument):
            lines.append(f"[document{': ' + block.title if block.title else ''}]")
    if not lines:
        return ""
    return f"[{message.role}]\n" + "\n".join(lines)


def render_history(messages: list[Message], *, max_chars: int) -> str:
    """Render ``messages`` oldest first, keeping the newest that fit."""
    tool_names: dict[str, str] = {}
    entries = [entry for entry in (_render_message(m, tool_names) for m in messages) if entry]
    kept: list[str] = []
    used = 0
    for entry in reversed(entries):
        if kept and used + len(entry) > max_chars:
            break
        if not kept and len(entry) > max_chars:
            entry = _clip(entry, max_chars)
        kept.append(entry)
        used += len(entry) + 2
    kept.reverse()
    omitted = len(entries) - len(kept)
    head = "The conversation so far, oldest first"
    head += f" ({omitted} earlier messages omitted):" if omitted else ":"
    return (
        "<conversation_history>\n" + head + "\n\n" + "\n\n".join(kept) + "\n</conversation_history>"
    )


def _is_plain_user(message: Message) -> bool:
    if message.role != "user":
        return False
    if isinstance(message.content, str):
        return True
    return not any(isinstance(block, ContentBlockToolResult) for block in message.content)


def build_prompt(messages: list[Message], *, max_chars: int) -> tuple[str, list[Attachment]]:
    """Prompt text and attachments for the messages a native session lacks.

    The last message, when it is a plain user message, is sent as is (its
    images and documents as attachments); everything before it is rendered
    as history. A tail that is not a user message (a turn restarted in the
    middle of its tool calls) is all history, followed by a request to
    continue.
    """
    if not messages:
        return CONTINUE_PROMPT, []
    final = messages[-1] if _is_plain_user(messages[-1]) else None
    history = messages[:-1] if final is not None else messages
    attachments: list[Attachment] = []
    text = CONTINUE_PROMPT
    if final is not None:
        if isinstance(final.content, str):
            text = final.content
        else:
            texts: list[str] = []
            for block in final.content:
                if isinstance(block, ContentBlockText):
                    texts.append(block.text)
                elif isinstance(block, ContentBlockImage | ContentBlockDocument):
                    attachments.append(block)
            text = "\n\n".join(t for t in texts if t)
        if not text.strip():
            text = "(see the attached content)" if attachments else CONTINUE_PROMPT
    if history and max_chars > 0:
        rendered = render_history(history, max_chars=max_chars)
        text = f"{rendered}\n\n{text}"
    return text, attachments


def _is_error(block: ContentBlockToolResult) -> bool:
    if block.execution_status is not None:
        return bool(derive_is_error(block.execution_status))
    return bool(block.is_error)


def tool_result_content(content: Any) -> list[dict[str, Any]]:
    """An AgentOS tool result body as MCP content blocks."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    blocks: list[dict[str, Any]] = []
    for item in content if isinstance(content, list) else [content]:
        if isinstance(item, ContentBlockText):
            blocks.append({"type": "text", "text": item.text})
        elif isinstance(item, ContentBlockImage):
            if item.source_type == "base64":
                blocks.append({"type": "image", "data": item.data, "mimeType": item.media_type})
            else:
                blocks.append({"type": "text", "text": f"[image: {item.data}]"})
        elif isinstance(item, dict) and item.get("type") == "text":
            blocks.append({"type": "text", "text": str(item.get("text") or "")})
        elif isinstance(item, dict) and item.get("type") == "image":
            source = as_dict(item.get("source"))
            if source.get("type") == "base64" and source.get("data"):
                blocks.append(
                    {
                        "type": "image",
                        "data": str(source["data"]),
                        "mimeType": str(source.get("media_type") or "image/png"),
                    }
                )
            else:
                blocks.append({"type": "text", "text": f"[image: {source.get('url') or ''}]"})
        else:
            try:
                rendered = json.dumps(item, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                rendered = str(item)
            blocks.append({"type": "text", "text": rendered})
    return blocks or [{"type": "text", "text": ""}]


def trailing_tool_results(
    messages: list[Message],
) -> tuple[dict[str, BridgeResult], str]:
    """Tool results after the last assistant message, and any user text there.

    The text is what a user (or a request hook) added while the tools ran;
    the caller hands it to the CLI together with the results.
    """
    results: dict[str, BridgeResult] = {}
    notes: list[str] = []
    for message in reversed(messages):
        if message.role != "user":
            break
        if isinstance(message.content, str):
            if message.content.strip():
                notes.append(message.content)
            continue
        texts: list[str] = []
        for block in message.content:
            if isinstance(block, ContentBlockToolResult):
                results[block.tool_use_id] = BridgeResult(
                    content=tool_result_content(block.content), is_error=_is_error(block)
                )
            elif isinstance(block, ContentBlockText) and block.text.strip():
                texts.append(block.text)
        if texts:
            notes.append("\n".join(texts))
    notes.reverse()
    return results, "\n\n".join(notes)
