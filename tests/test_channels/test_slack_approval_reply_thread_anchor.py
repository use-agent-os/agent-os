"""The reply enqueued after a Slack approval click must thread under the
prompt it answered when that prompt is a top-level (non-threaded) message.

``_handle_slack_interactive`` synthesizes a fake inbound event for
``parse_event`` so the "Approve"/"Deny" acknowledgement can flow back through
the normal reply pipeline. It copied ``orig_message.get("thread_ts")`` but
never ``orig_message.get("ts")``. ``parse_event`` sets ``metadata["ts"]`` from
whatever ``ts`` key is present -- absent here, so it landed as ``None`` -- and
``_reply_thread_ts`` (used by ``build_reply_message`` /
``streaming_reply_kwargs``) falls back to ``metadata["ts"]`` only when
``thread_ts`` is missing. When the approval prompt itself was never posted in
a thread (``orig_message["thread_ts"]`` is absent), both fields ended up
``None`` and the agent's reply to the click posted as an unthreaded top-level
message instead of threading under the approval prompt -- silently losing the
thread anchor, most confusingly when several approvals are pending at once in
the same channel.
"""

from __future__ import annotations

import asyncio

import pytest

from agentos.channels.slack import SlackChannel
from agentos.gateway import approval_custody
from agentos.gateway.approval_custody import Requester, record_prompt_requester
from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue

CHANNEL_ID = "C12345"
USER_ID = "U12345"
OTHER_USER_ID = "U67890"
PROMPT_TS = "1700000000.000100"
# A refused press enqueues nothing, so an unbounded receive() would wait forever.
RECEIVE_TIMEOUT = 2.0


@pytest.fixture(autouse=True)
def _clean_approval_queue():
    reset_approval_queue()
    approval_custody._PROMPT_REQUESTERS.clear()
    yield
    reset_approval_queue()
    approval_custody._PROMPT_REQUESTERS.clear()


def _channel() -> SlackChannel:
    channel = SlackChannel(
        token="xoxb-test",
        slack_channel_id=CHANNEL_ID,
        reply_in_thread=True,
        allowed_user_ids=[USER_ID, OTHER_USER_ID],
    )
    return channel


def _click(approval_id: str, *, message: dict, user_id: str = USER_ID) -> dict:
    return {
        "type": "block_actions",
        "user": {"id": user_id},
        "channel": {"id": CHANNEL_ID},
        "team": {"id": "T1"},
        "message": message,
        "actions": [{"value": f"approve:{approval_id}"}],
    }


def _pending() -> str:
    # The approval belongs to this Slack channel's session: only that chat may
    # answer it (approval custody), and in a channel only the sender who
    # started the turn may press.
    approval_id = get_approval_queue().request(
        "exec",
        {
            "argv": ["ls"],
            "action_kind": "exec",
            "sessionKey": f"agent:main:slack:channel:{CHANNEL_ID}",
        },
    )
    record_prompt_requester(approval_id, Requester(USER_ID))
    return approval_id


@pytest.mark.asyncio
async def test_reply_threads_under_a_top_level_approval_prompt() -> None:
    """The approval prompt itself was posted top-level (no thread_ts): the
    enqueued reply must thread under the prompt's own ts, not post bare."""
    channel = _channel()
    approval_id = _pending()
    # No "thread_ts" on the original message -- it was a top-level post.
    await channel._handle_slack_interactive(
        _click(approval_id, message={"text": "Approve?", "blocks": [], "ts": PROMPT_TS})
    )

    msg = await asyncio.wait_for(channel.receive(), RECEIVE_TIMEOUT)

    assert channel._reply_thread_ts(msg) == PROMPT_TS


@pytest.mark.asyncio
async def test_reply_still_threads_under_an_existing_thread() -> None:
    """When the prompt was itself already inside a thread, that thread_ts
    keeps winning (unchanged behavior)."""
    channel = _channel()
    approval_id = _pending()
    await channel._handle_slack_interactive(
        _click(
            approval_id,
            message={
                "text": "Approve?",
                "blocks": [],
                "ts": "1700000000.000200",
                "thread_ts": PROMPT_TS,
            },
        )
    )

    msg = await asyncio.wait_for(channel.receive(), RECEIVE_TIMEOUT)

    assert channel._reply_thread_ts(msg) == PROMPT_TS


@pytest.mark.asyncio
async def test_a_refused_group_press_returns_promptly_and_enqueues_nothing() -> None:
    """Another member's press is refused: the handler returns at once, no
    acknowledgement is enqueued and the approval stays pending."""
    channel = _channel()
    approval_id = _pending()

    await asyncio.wait_for(
        channel._handle_slack_interactive(
            _click(
                approval_id,
                message={"text": "Approve?", "blocks": [], "ts": PROMPT_TS},
                user_id=OTHER_USER_ID,
            )
        ),
        RECEIVE_TIMEOUT,
    )

    assert channel._queue.empty()
    assert not get_approval_queue().get(approval_id).resolved
