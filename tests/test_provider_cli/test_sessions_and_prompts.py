"""Session bindings (which native session continues a conversation) and prompts."""

from __future__ import annotations

import json
from pathlib import Path

from agentos.execution_status import runtime_execution_status
from agentos.provider.cli.prompting import (
    CONTINUE_PROMPT,
    build_prompt,
    tool_result_content,
    trailing_tool_results,
)
from agentos.provider.cli.sessions import (
    SessionBindingStore,
    chain_hashes,
    make_binding,
    match_binding,
)
from agentos.provider.types import (
    ContentBlockImage,
    ContentBlockText,
    ContentBlockToolResult,
    ContentBlockToolUse,
    Message,
)


def _user(text: str) -> Message:
    return Message(role="user", content=text)


def _assistant(text: str) -> Message:
    return Message(role="assistant", content=[ContentBlockText(text=text)])


def _tool_turn() -> list[Message]:
    return [
        _user("look it up"),
        Message(
            role="assistant",
            content=[
                ContentBlockText(text="checking"),
                ContentBlockToolUse(id="t1", name="lookup", input={"q": "a"}),
            ],
        ),
        Message(role="user", content=[ContentBlockToolResult(tool_use_id="t1", content="A")]),
    ]


def _bind(messages: list[Message], reply: str, model: str = "m"):
    return make_binding(
        provider_id="claude_cli",
        session_key="s",
        native_id="native-1",
        model=model,
        messages=messages,
        reply_text=reply,
    )


def test_next_turn_matches_and_reports_what_is_unseen() -> None:
    seen = _tool_turn()
    binding = _bind(seen, "the answer is A")
    transcript = [*seen, _assistant("the answer is A"), _user("thanks, and B?")]

    start = match_binding(binding, transcript, model="m")

    assert start == len(seen) + 1
    assert transcript[start:] == [_user("thanks, and B?")]


def test_reply_is_compared_ignoring_whitespace_only() -> None:
    binding = _bind([_user("q")], "two  words\n")

    assert match_binding(binding, [_user("q"), _assistant("two words"), _user("n")], model="m")
    assert (
        match_binding(binding, [_user("q"), _assistant("other words"), _user("n")], model="m")
        is None
    )


def test_changed_history_model_or_missing_reply_does_not_match() -> None:
    seen = _tool_turn()
    binding = _bind(seen, "ok")
    reply, new = _assistant("ok"), _user("next")

    assert match_binding(binding, [*seen, reply, new], model="other-model") is None
    edited = [_user("look it up, please"), *seen[1:], reply, new]
    assert match_binding(binding, edited, model="m") is None
    compacted = [_user("[summary of earlier conversation]"), reply, new]
    assert match_binding(binding, compacted, model="m") is None
    # The transcript ends where the CLI stopped: nothing new to send.
    assert match_binding(binding, seen, model="m") is None
    # The reply never made it into the transcript.
    assert match_binding(binding, [*seen, new], model="m") is None


def test_shrunk_tool_payloads_in_history_still_match() -> None:
    seen = _tool_turn()
    binding = _bind(seen, "ok")
    shrunk = [
        seen[0],
        Message(
            role="assistant",
            content=[
                ContentBlockText(text="checking"),
                ContentBlockToolUse(id="t1", name="lookup", input={"_projected": True}),
            ],
        ),
        Message(
            role="user",
            content=[ContentBlockToolResult(tool_use_id="t1", content="[result omitted]")],
        ),
    ]

    assert match_binding(binding, [*shrunk, _assistant("ok"), _user("next")], model="m")


def test_request_only_notes_at_the_tail_do_not_break_the_match() -> None:
    transcript = _tool_turn()
    # The request carried notes that are never written to the transcript.
    binding = _bind([*transcript, _user("[hook note]"), _user("[retry nudge]")], "ok")

    start = match_binding(binding, [*transcript, _assistant("ok"), _user("next")], model="m")

    assert start == len(transcript) + 1


def test_turn_answered_elsewhere_in_between_is_part_of_the_unseen_tail() -> None:
    binding = _bind([_user("q1")], "a1")
    transcript = [_user("q1"), _assistant("a1"), _user("q2"), _assistant("a2"), _user("q3")]

    start = match_binding(binding, transcript, model="m")

    assert transcript[start:] == [_user("q2"), _assistant("a2"), _user("q3")]
    text, _ = build_prompt(transcript[start:], max_chars=10_000)
    assert "<conversation_history>" in text and "a2" in text
    assert text.endswith("q3")


def test_chain_hashes_identify_prefixes() -> None:
    messages = _tool_turn()
    chain = chain_hashes(messages)

    assert len(chain) == len(messages) + 1
    assert len(set(chain)) == len(chain)
    assert chain_hashes(messages[:2]) == chain[:3]


def test_store_round_trip_overwrite_and_drop(tmp_path: Path) -> None:
    store = SessionBindingStore(tmp_path / "state" / "sessions.json")
    assert store.get("claude_cli", "s") is None

    store.put(_bind([_user("q")], "a"))
    loaded = store.get("claude_cli", "s")
    assert loaded is not None and loaded.native_id == "native-1"
    assert store.get("codex_cli", "s") is None  # per provider

    store.drop("claude_cli", "s")
    assert store.get("claude_cli", "s") is None
    # Ids and hashes only: no message text reaches the file.
    store.put(_bind([_user("a very secret question")], "a very secret answer"))
    on_disk = (tmp_path / "state" / "sessions.json").read_text(encoding="utf-8")
    assert "secret" not in on_disk
    assert json.loads(on_disk)["version"] == 1


def test_store_caps_count_and_age(tmp_path: Path) -> None:
    store = SessionBindingStore(tmp_path / "sessions.json", max_bindings=2, max_age_s=100.0)
    import time

    now = time.time()
    for index, age in enumerate((50.0, 30.0, 10.0)):
        binding = make_binding(
            provider_id="codex_cli",
            session_key=f"s{index}",
            native_id=f"n{index}",
            model="m",
            messages=[_user("q")],
            reply_text="a",
            now=now - age,
        )
        store.put(binding)

    assert store.get("codex_cli", "s0") is None  # oldest evicted
    assert store.get("codex_cli", "s1") is not None
    assert store.get("codex_cli", "s2") is not None

    stale = make_binding(
        provider_id="codex_cli",
        session_key="old",
        native_id="n",
        model="m",
        messages=[_user("q")],
        reply_text="a",
        now=now - 500.0,
    )
    store.put(stale)
    assert store.get("codex_cli", "old") is None


def test_store_survives_a_corrupt_file(tmp_path: Path) -> None:
    path = tmp_path / "sessions.json"
    path.write_text("{not json", encoding="utf-8")
    store = SessionBindingStore(path)

    assert store.get("claude_cli", "s") is None
    store.put(_bind([_user("q")], "a"))
    assert store.get("claude_cli", "s") is not None


def test_single_message_is_sent_as_is_with_its_attachments() -> None:
    image = ContentBlockImage(media_type="image/png", data="aGk=")
    text, attachments = build_prompt(
        [Message(role="user", content=[image, ContentBlockText(text="what is this?")])],
        max_chars=12_000,
    )

    assert text == "what is this?"
    assert attachments == [image]

    text, attachments = build_prompt([Message(role="user", content=[image])], max_chars=100)
    assert text == "(see the attached content)" and attachments == [image]


def test_new_session_is_seeded_with_bounded_history_newest_kept() -> None:
    history: list[Message] = []
    for index in range(30):
        history += [_user(f"question {index} " + "x" * 200), _assistant(f"answer {index}")]
    history += _tool_turn() + [_assistant("the answer is A")]

    text, _ = build_prompt([*history, _user("and now?")], max_chars=1500)

    assert text.endswith("</conversation_history>\n\nand now?")
    assert "the answer is A" in text
    assert '[called tool `lookup` with {"q": "a"}]' in text
    assert "[result of `lookup`]\nA" in text
    assert "question 0 " not in text
    assert "earlier messages omitted" in text
    assert len(text) < 1500 + 400

    # ``reseed_max_chars = 0`` sends only the new message.
    assert build_prompt([*history, _user("and now?")], max_chars=0)[0] == "and now?"


def test_transcript_ending_in_tool_results_asks_to_continue() -> None:
    text, attachments = build_prompt(_tool_turn(), max_chars=5000)

    assert text.endswith(CONTINUE_PROMPT)
    assert "[result of `lookup`]" in text
    assert attachments == []


def test_trailing_tool_results_become_mcp_content() -> None:
    messages = [
        *_tool_turn()[:2],
        Message(
            role="user",
            content=[
                ContentBlockToolResult(tool_use_id="t1", content="plain"),
                ContentBlockToolResult(
                    tool_use_id="t2",
                    content=[
                        {"type": "text", "text": "with image"},
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": "aGk=",
                            },
                        },
                    ],
                    is_error=True,
                ),
                ContentBlockToolResult(
                    tool_use_id="t3",
                    content="failed",
                    execution_status=runtime_execution_status("error", reason="boom"),
                ),
            ],
        ),
        _user("one more thing"),
    ]

    results, note = trailing_tool_results(messages)

    assert results["t1"].content == [{"type": "text", "text": "plain"}]
    assert results["t1"].is_error is False
    assert results["t2"].is_error is True
    assert results["t2"].content[1] == {"type": "image", "data": "aGk=", "mimeType": "image/jpeg"}
    assert results["t3"].is_error is True
    assert note == "one more thing"
    # Results before the last assistant message belong to an earlier step.
    assert trailing_tool_results([*messages, _assistant("done"), _user("next")])[0] == {}


def test_tool_result_content_never_comes_back_empty() -> None:
    assert tool_result_content([]) == [{"type": "text", "text": ""}]
    assert tool_result_content([{"type": "custom", "x": 1}]) == [
        {"type": "text", "text": '{"type": "custom", "x": 1}'}
    ]
