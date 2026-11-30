"""Drive the real ``run_channel_dispatch`` loop with channels whose every side effect is visible.

The turn runner, session manager and RPC dispatcher are tripwires: touching one fails the
test, so "nothing reached an agent turn, a transcript or a slash command" is observed,
not assumed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from typing import Any

from agentos.channels._util import AccessDecision
from agentos.channels.types import IncomingMessage
from agentos.gateway.channel_dispatch import run_channel_dispatch
from agentos.gateway.setup_channels import COMMAND


class Tripwire:
    """Any use of it is a test failure."""

    def __init__(self, what: str) -> None:
        self._what = what

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"{self._what} was reached: .{name}")

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"{self._what} was called")


class FakeChannel:
    """A channel with the hooks the dispatcher reads; admits only the senders it is given."""

    supports_slash_commands = True

    def __init__(self, name: str, admitted: Iterable[str], *, mentioned: bool = False) -> None:
        self.name = name
        self.admitted = set(admitted)
        self.mentioned = mentioned
        self.queue: asyncio.Queue[IncomingMessage] = asyncio.Queue()
        self.sent: list[Any] = []
        self.denials: list[tuple[IncomingMessage, str]] = []
        self.notices: list[IncomingMessage] = []

    def enqueue(self, message: IncomingMessage) -> None:
        self.queue.put_nowait(message)

    async def receive(self) -> IncomingMessage:
        return await self.queue.get()

    async def send(self, message: Any) -> None:
        self.sent.append(message)

    def evaluate_access(
        self, message: IncomingMessage, *, is_group: bool, mentioned: bool
    ) -> AccessDecision:
        if is_group and not mentioned:
            return AccessDecision(admit=False, reason="not_mentioned_in_group")
        if message.sender_id not in self.admitted:
            return AccessDecision(admit=False, reason="not_in_allowlist")
        return AccessDecision(admit=True, reason="group_admitted" if is_group else "dm_admitted")

    def is_group_mentioned(self, message: IncomingMessage) -> bool:
        return self.mentioned

    def record_access_denial(self, message: IncomingMessage, reason: str) -> None:
        self.denials.append((message, reason))

    async def notify_access_denied(self, message: IncomingMessage) -> None:
        self.notices.append(message)

    @property
    def replies(self) -> list[str]:
        return [str(m.content) for m in self.sent]


def key_for(prefix: str) -> Callable[[IncomingMessage], str]:
    """The session key shape the channel manager builds: group or direct by ``is_group``."""

    def build(message: IncomingMessage) -> str:
        group = bool((message.metadata or {}).get("is_group"))
        kind = "group" if group else "direct"
        peer = message.channel_id if group else message.sender_id
        return f"agent:main:{prefix}:{kind}:{peer}"

    return build


def message(
    sender: str, text: str, *, group: bool | None = False, **metadata: Any
) -> IncomingMessage:
    """An inbound message; ``group=None`` leaves ``is_group`` out of the metadata altogether."""
    meta = dict(metadata)
    if group is not None:
        meta["is_group"] = group
    return IncomingMessage(sender_id=sender, channel_id="chat-1", content=text, metadata=meta)


async def drive(
    channel: Any,
    messages: Iterable[IncomingMessage],
    *,
    session_key_builder: Callable[[IncomingMessage], str] | None = None,
    prefix: str | None = None,
) -> None:
    """Run the dispatch loop until it has taken every message; fail if it raised."""
    taken = list(messages)
    for item in taken:
        channel.enqueue(item)
    name = prefix or channel.name
    idle = asyncio.Event()
    remaining = len(taken)
    original = channel.receive

    async def receive() -> IncomingMessage:
        nonlocal remaining
        if remaining == 0:
            idle.set()  # the loop came back for more: it finished every message
        item = await original()
        remaining -= 1
        return item

    channel.receive = receive
    task = asyncio.create_task(
        run_channel_dispatch(
            channel,
            turn_runner=Tripwire("an agent turn"),
            session_manager=Tripwire("the session store"),
            session_key_builder=session_key_builder or key_for(name),
            session_prefix=name,
            rpc_dispatcher=Tripwire("a slash command"),
            channel_rpc_context_factory=lambda _envelope: Tripwire("a slash command context"),
        )
    )
    waiter = asyncio.ensure_future(idle.wait())
    try:
        await asyncio.wait({task, waiter}, timeout=10, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            task.result()  # re-raise a tripwire
        assert idle.is_set(), "the dispatch loop did not finish the messages"
    finally:
        waiter.cancel()
        task.cancel()
        await asyncio.gather(task, waiter, return_exceptions=True)
        channel.receive = original


__all__ = ["COMMAND", "FakeChannel", "Tripwire", "drive", "key_for", "message"]
