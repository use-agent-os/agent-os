"""Background completion delivery for subagent spawn groups."""

from __future__ import annotations

import asyncio
import inspect
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal

import structlog

from agentos.channels.types import OutgoingMessage
from agentos.session.models import AgentTaskStatus
from agentos.session.terminal_reply import sanitize_agent_error

log = structlog.get_logger(__name__)

EventEmitter = Callable[[str, str, dict[str, Any]], Awaitable[None]]
#: Told whether a parent wake reached the task runtime (``None`` = accepted).
EnqueueResult = Callable[[BaseException | None], Awaitable[None]]
#: Entered right before a wake is enqueued; yields whether it is still owed.
DispatchGuard = Callable[[], AbstractAsyncContextManager[bool]]
#: A task group's phase, sent as ``session.event.task_group.<phase>``. The
#: gateway's event registry (``agentos.gateway.contract.events``) reads it.
TaskGroupPhase = Literal["waiting", "synthesizing", "done", "failed"]


@asynccontextmanager
async def _always_owed() -> AsyncIterator[bool]:
    yield True


async def _report(callback: EnqueueResult | None, error: BaseException | None) -> None:
    if callback is None:
        return
    try:
        await callback(error)
    except Exception:  # noqa: BLE001 - a reporting failure must not break delivery
        log.warning("background_completion.enqueue_report_failed", exc_info=True)


ChannelManagerRef = Callable[[], Any | None]


@dataclass(frozen=True)
class _DeliveryResult:
    status: str
    error_class: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class _DeliveryTarget:
    channel_name: str
    channel_id: str | None = None
    thread_id: str | None = None


class _SynthesisStreamCollector:
    """Collect the final assistant text emitted by one synthesis task."""

    def __init__(self, delivery_target: _DeliveryTarget | None = None) -> None:
        #: The chat the turn's text is delivered to, if any.
        self.delivery_target = delivery_target
        self._text_deltas: list[str] = []
        self._done_text = ""
        #: ``sessions_spawn`` started children whose results come later.
        self._spawned = False
        #: Each successful ``message`` send's ``(target, thread_id)``.
        self._message_sends: list[tuple[str | None, str | None]] = []

    async def __call__(self, event: Any) -> None:
        self.note(event)

    def note(self, event: Any) -> None:
        event_kind = _event_kind(event)
        if event_kind == "text_delta":
            text = _optional_str(_event_value(event, "text"))
            if text:
                self._text_deltas.append(text)
        elif event_kind == "done":
            text = _optional_str(_event_value(event, "text"))
            if text:
                self._done_text = text
        elif event_kind == "tool_result" and _event_value(event, "is_error") is not True:
            tool_name = _event_value(event, "tool_name")
            arguments = _event_value(event, "arguments")
            action = arguments.get("action") if isinstance(arguments, dict) else None
            if tool_name == "sessions_spawn":
                self._spawned = True
            elif tool_name == "message" and action in (None, "", "send"):
                args = arguments if isinstance(arguments, dict) else {}
                self._message_sends.append(
                    (_id_str(args.get("target")), _id_str(args.get("thread_id")))
                )

    def handed_on(self, delivery_target: _DeliveryTarget | None) -> bool:
        """Whether the turn answered some other way than its own text.

        It delegated again (spawned children, whose results come later), or
        sent its answer with the ``message`` tool to the chat that asked.
        A send to another chat is not that chat's answer.
        """
        if self._spawned:
            return True
        return any(
            _message_send_reaches(target, thread_id, delivery_target)
            for target, thread_id in self._message_sends
        )

    def text(self) -> str:
        if self._text_deltas:
            return "".join(self._text_deltas)
        return self._done_text

    def silent(self) -> bool:
        """The turn answered with a silent sentinel (``NO_REPLY``): it chose to say nothing."""
        from agentos.engine.runtime import _SENTINELS, _unwrap_sentinel

        text = self.text()
        return bool(text) and _unwrap_sentinel(text) in _SENTINELS

    def answered(self, delivery_target: _DeliveryTarget) -> bool:
        """Whether the turn surely gave *delivery_target* an answer of its own.

        Text, or a ``message`` send to that chat. Stricter than
        :meth:`handed_on`, which gives a send whose chat cannot be told the
        benefit of the doubt: here the doubt means "not answered".
        """
        if self.text().strip() and not self.silent():
            return True
        chat = (delivery_target.channel_id, delivery_target.thread_id)
        return any(
            any(_same_chat_id(sent, asked) for sent in (target, thread_id) for asked in chat)
            and _message_send_reaches(target, thread_id, delivery_target)
            for target, thread_id in self._message_sends
        )


#: Tools that give a turn a subagent's result inside itself.
_RESULT_TOOLS = frozenset({"sessions_yield", "sessions_history"})


class TurnAnswerWatch:
    """What a turn told its chat after it last took a subagent's result in.

    "Let me ask a helper", said before the wait, is not an answer with the
    helper's result.
    """

    def __init__(self) -> None:
        self._since = _SynthesisStreamCollector()
        self._streamed = False

    def note(self, event: Any) -> None:
        kind = _event_kind(event)
        if kind == "tool_result" and _event_value(event, "tool_name") in _RESULT_TOOLS:
            self._since = _SynthesisStreamCollector()
            return
        if kind == "text_delta":
            self._streamed = True
        elif kind == "done" and self._streamed:
            return  # the whole turn's text again, what came before the wait included
        self._since.note(event)

    def answered_chat(
        self, envelope: Any, stream_event_sink: Any
    ) -> tuple[str, str | None, str | None] | None:
        """The chat ``(channel, to, thread)`` the turn answered, if it surely did.

        A wake turn's text goes where its collector delivers it; any other
        turn's goes to its route's reply target.
        """
        if isinstance(stream_event_sink, _SynthesisStreamCollector):
            chat = stream_event_sink.delivery_target
        elif getattr(getattr(envelope, "reply_target", None), "kind", None) == "channel":
            chat = _delivery_target_from_envelope(envelope)
        else:
            chat = None
        if chat is None or not self._since.answered(chat):
            return None
        return (chat.channel_name, chat.channel_id, chat.thread_id)


def _id_str(value: Any) -> str | None:
    """A chat/thread id as text; a numeric id names the same chat."""
    if isinstance(value, str) and value:
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def _chat_id_kind(value: str) -> str | None:
    """The namespace an id's shape unambiguously belongs to, if any.

    Only shapes that name one kind of thing across the adapters: a Slack
    conversation (``C``/``G``/``D`` ids) is not a Slack user (``U``/``W``
    ids, which address that user's DM), a numeric id is a Telegram chat or
    topic or a Discord channel, a ``<seconds>.<microseconds>`` value is a
    Slack ``thread_ts``, and a Teams conversation id carries ``@thread.``.
    Everything else -- a mailbox address, an email ``Message-ID`` thread
    key (the same ``local@domain`` shape as a mailbox, so the two can
    never be told apart by shape), a Telegram ``@username``, a channel
    name -- has no kind here: it cannot be compared with the asking
    chat's id, so it never proves a send went elsewhere.
    """
    if re.fullmatch(r"[CGD](?=[A-Z0-9]*\d)[A-Z0-9]+", value):
        return "slack-conversation"
    if re.fullmatch(r"[UW](?=[A-Z0-9]*\d)[A-Z0-9]+", value):
        return "slack-user"
    if re.fullmatch(r"-?\d+", value):
        return "numeric"
    if re.fullmatch(r"\d+\.\d+", value):
        return "timestamp"
    if "@thread." in value:
        return "teams-conversation"
    return None


def _normalized_chat_id(value: str) -> str:
    """*value* without the part that names a message inside the chat.

    A Teams channel-thread conversation id appends ``;messageid=<id>`` to
    the conversation id; the conversation is the same with or without it.
    """
    if "@thread." in value:
        return value.split(";", 1)[0]
    return value


def _same_chat_id(left: str | None, right: str | None) -> bool:
    return (
        left is not None
        and right is not None
        and _normalized_chat_id(left) == _normalized_chat_id(right)
    )


def _same_kind_differs(left: str | None, right: str | None) -> bool:
    """Whether two ids are the same kind of id naming different chats.

    Different text is not a different chat: an email send is addressed to
    a mailbox while the asking route is keyed by the thread's
    ``Message-ID``, and a Slack DM send may name the user (``U...``)
    while the route names the DM conversation (``D...``). Only ids of
    one kind that differ prove the send went to another chat.
    """
    if left is None or right is None or _same_chat_id(left, right):
        return False
    kind = _chat_id_kind(left)
    return kind is not None and kind == _chat_id_kind(right)


def _message_send_reaches(
    target: str | None, thread_id: str | None, delivery_target: _DeliveryTarget | None
) -> bool:
    """Whether a ``message`` send can be the answer of the chat that asked.

    Conservative: a send counts unless it provably went to another chat,
    or to a different thread of that chat. Proof needs ids of the same
    kind that differ (see :func:`_same_kind_differs`); ids that cannot be
    compared -- an email mailbox against a ``Message-ID`` thread key, a
    Slack user id or channel name against a conversation id, a Telegram
    ``@username`` against a numeric chat id -- count as before this
    check existed, so an answer that reached the asking chat is never
    followed by the failure notice. The channel name is never compared
    either: it is a configured name with aliases (``tg`` for
    ``telegram``, or a personal name for either). A send that names no
    target, and any send when there is no delivery target (the console),
    counts as before.
    """
    if delivery_target is None:
        return True
    channel_id = delivery_target.channel_id
    delivery_thread = delivery_target.thread_id
    if _same_chat_id(thread_id, channel_id):
        # Discord, MS Teams and email are addressed by ``thread_id`` when
        # one is given (the message tool puts it in ``reply_to``), so a
        # send whose thread is the asking chat reached it whatever its
        # target names (a parent channel, a mailbox).
        return True
    if _same_chat_id(target, channel_id) or _same_chat_id(target, delivery_thread):
        # The asking chat (or its thread, addressed as the target): only
        # a provably different thread is not its answer.
        return not _same_kind_differs(thread_id, delivery_thread)
    if _same_kind_differs(target, channel_id):
        # Another chat. A matching thread does not rescue it: on the
        # adapters where the target selects the chat (Telegram, Slack)
        # the thread is inside the target chat, so the same topic or
        # ``thread_ts`` in another chat is still another chat.
        return False
    if (
        channel_id is None
        and _same_kind_differs(target, delivery_thread)
        and not _same_chat_id(thread_id, delivery_thread)
    ):
        # Only the thread is known, and the send names a different one.
        return False
    return not _same_kind_differs(thread_id, delivery_thread)


#: Sent to the chat when the turn that was to answer with the subagents'
#: results broke. Fixed wording: an error message can echo a subagent's words.
WAKE_FAILED_NOTICE = (
    "The subagents finished, but the answer with their results could not be written. "
    "Ask again in this chat to get them."
)
#: Ends of that turn nobody chose: a stop (``cancelled``) is answered where it
#: was asked, and a restart (``abandoned``) has its own recovery. A turn a
#: request hook refused (``blocked``) wrote no answer either.
_UNANSWERED_STATUSES = frozenset(
    {
        AgentTaskStatus.FAILED.value,
        AgentTaskStatus.TIMEOUT.value,
        AgentTaskStatus.BLOCKED.value,
    }
)


class BackgroundCompletionManager:
    """Bridge completed subagent groups back to every user-facing entry point.

    The manager is intentionally process-local. It emits replayable
    ``session.event.task_group.*`` frames, schedules a parent synthesis turn,
    and best-effort delivers the final synthesized assistant text to the saved
    channel route.
    """

    def __init__(
        self,
        *,
        session_manager: Any,
        event_emitter: EventEmitter | None = None,
        channel_manager_ref: ChannelManagerRef | None = None,
    ) -> None:
        self._session_manager = session_manager
        self._event_emitter = event_emitter
        self._channel_manager_ref = channel_manager_ref or (lambda: None)
        self._state_lock = asyncio.Lock()
        self._waiting_groups: set[str] = set()
        self._wake_groups: set[str] = set()
        # Groups whose wake is not enqueued yet (it waits for the parent's
        # task), and who is told once it was, or failed to be.
        self._enqueue_reports: dict[str, EnqueueResult | None] = {}
        self._delivery_attempted: set[str] = set()
        self._delivery_targets: dict[str, _DeliveryTarget] = {}
        self._watch_tasks: set[asyncio.Task[None]] = set()
        self._closing = False

    @staticmethod
    def group_id(parent_session_key: str, parent_task_id: str) -> str:
        return f"subagent:{parent_session_key}:{parent_task_id}"

    async def emit_waiting(
        self,
        *,
        parent_session_key: str,
        parent_task_id: str,
        pending_count: int | None = None,
    ) -> None:
        group_id = self.group_id(parent_session_key, parent_task_id)
        async with self._state_lock:
            if group_id in self._waiting_groups or group_id in self._wake_groups:
                return
            self._waiting_groups.add(group_id)
        payload = self._base_payload(
            parent_session_key=parent_session_key,
            parent_task_id=parent_task_id,
            status="waiting",
        )
        if pending_count is not None:
            payload["pending_count"] = pending_count
        await self._emit(parent_session_key, "waiting", payload)

    async def capture_delivery_target(
        self,
        *,
        parent_session_key: str,
        parent_task_id: str,
        task_runtime: Any,
    ) -> None:
        group_id = self.group_id(parent_session_key, parent_task_id)
        delivery_target = await _capture_delivery_target(
            session_manager=self._session_manager,
            task_runtime=task_runtime,
            parent_session_key=parent_session_key,
            parent_task_id=parent_task_id,
        )
        if delivery_target is None:
            return
        async with self._state_lock:
            if self._closing:
                return
            self._delivery_targets.setdefault(group_id, delivery_target)

    async def send_parent_wake(
        self,
        *,
        parent_session_key: str,
        parent_task_id: str,
        payloads: list[dict[str, Any]],
        task_runtime: Any,
        message: str,
        provenance: dict[str, Any],
        on_enqueue_result: EnqueueResult | None = None,
        idempotency_key: str | None = None,
        dispatch_guard: DispatchGuard | None = None,
    ) -> None:
        """Schedule a parent wake without waiting inline for same-session work.

        *on_enqueue_result* is awaited once the wake was handed to the task
        runtime: with ``None`` when it was accepted, with the exception when it
        was not (the durable outbox in ``gateway/subagent_wakes.py`` then
        retries, and reports a ``failed`` group only once it gives up, through
        :meth:`emit_wake_dropped`). A group whose wake was enqueued before
        reports ``None``; one whose wake still waits to be enqueued is not
        woken twice, and the latest caller is told that wake's outcome.
        *idempotency_key* is passed to ``TaskRuntime.send``: a wake turn
        already queued under it is not queued again.

        *dispatch_guard* is entered right before the wake is enqueued, after
        the wait for the parent's task: it yields whether the wake is still
        owed. One that is not (the parent was stopped or reported meanwhile)
        is not sent, and reports ``None``: nothing is left to retry.
        """
        group_id = self.group_id(parent_session_key, parent_task_id)
        delivery_target = await _capture_delivery_target(
            session_manager=self._session_manager,
            task_runtime=task_runtime,
            parent_session_key=parent_session_key,
            parent_task_id=parent_task_id,
        )
        task: asyncio.Task[None] | None = None
        async with self._state_lock:
            closing = self._closing
            already_waking = not closing and group_id in self._wake_groups
            if already_waking and group_id in self._enqueue_reports:
                # Not sent yet, so not accepted either: it reports when it is.
                if on_enqueue_result is not None:
                    self._enqueue_reports[group_id] = on_enqueue_result
                return
            if not closing and not already_waking:
                self._wake_groups.add(group_id)
                self._enqueue_reports[group_id] = on_enqueue_result
                self._waiting_groups.discard(group_id)
                delivery_target = self._delivery_targets.get(group_id) or delivery_target
                if delivery_target is not None:
                    self._delivery_targets[group_id] = delivery_target
                task = asyncio.create_task(
                    self._enqueue_and_watch_parent_wake(
                        parent_session_key=parent_session_key,
                        parent_task_id=parent_task_id,
                        payloads=payloads,
                        task_runtime=task_runtime,
                        message=message,
                        provenance=provenance,
                        delivery_target=delivery_target,
                        idempotency_key=idempotency_key,
                        dispatch_guard=dispatch_guard,
                    )
                )
                self._watch_tasks.add(task)
        if closing:
            await _report(on_enqueue_result, RuntimeError("completion manager is closing"))
            return
        if already_waking or task is None:
            await _report(on_enqueue_result, None)
            return

        task.add_done_callback(self._watch_tasks.discard)

    async def origin_channel_of(
        self, *, session_key: str, task_id: str, task_runtime: Any
    ) -> dict[str, str | None] | None:
        """The chat channel the running turn *task_id* answers to; ``None`` at the console.

        For work that outlives the turn and answers later by a turn of its own
        (a reply from another session): the target is read now, while the
        turn's route is at hand.
        """
        target = await _capture_delivery_target(
            session_manager=self._session_manager,
            task_runtime=task_runtime,
            parent_session_key=session_key,
            parent_task_id=task_id,
        )
        if target is None:
            return None
        return {
            "channel_name": target.channel_name,
            "channel_id": target.channel_id,
            "thread_id": target.thread_id,
        }

    async def deliver_to_origin_channel(
        self,
        *,
        session_key: str,
        target: dict[str, Any],
        delivery_id: str,
        send: Callable[[Any], Awaitable[Any]],
        task_runtime: Any,
    ) -> Any:
        """Queue a turn through *send* and post its answer to the chat *target*.

        *send* is given the stream sink that collects the turn's text and
        returns the task handle; it raises when the turn was not queued. The
        answer is posted once the turn ends, from this process only: a
        gateway restart in between leaves it in the session's transcript.
        Returns the handle.
        """
        collector = _SynthesisStreamCollector()
        handle = await send(collector)
        delivery_target = _delivery_target_from_fields(
            channel_name=target.get("channel_name"),
            channel_id=target.get("channel_id"),
            thread_id=target.get("thread_id"),
        )
        task_id = getattr(handle, "task_id", None)
        if (
            delivery_target is None
            or getattr(handle, "deduplicated", False) is True
            or not isinstance(task_id, str)
            or not task_id
        ):
            # No chat to post to, or this turn was queued before (a retried
            # delivery): whoever queued it first watches it.
            return handle
        async with self._state_lock:
            if self._closing:
                return handle
            watch = asyncio.create_task(
                self._post_turn_answer(
                    session_key=session_key,
                    group_id=f"origin:{delivery_id}",
                    task_id=task_id,
                    collector=collector,
                    delivery_target=delivery_target,
                    task_runtime=task_runtime,
                )
            )
            self._watch_tasks.add(watch)
        watch.add_done_callback(self._watch_tasks.discard)
        return handle

    async def _post_turn_answer(
        self,
        *,
        session_key: str,
        group_id: str,
        task_id: str,
        collector: _SynthesisStreamCollector,
        delivery_target: _DeliveryTarget,
        task_runtime: Any,
    ) -> None:
        try:
            record = await task_runtime.wait(task_id)
        except Exception:  # noqa: BLE001 - the answer stays in the transcript
            log.warning(
                "background_completion.origin_turn_wait_failed",
                session_key=session_key,
                task_id=task_id,
                exc_info=True,
            )
            return
        answer = ""
        if _status_value(getattr(record, "status", None)) == AgentTaskStatus.SUCCEEDED.value:
            answer = collector.text()
            if not answer.strip() or collector.silent():
                answer = ""  # nothing to say, or it chose to say nothing
        try:
            delivery = await self._deliver_channel_final(
                group_id=group_id,
                parent_session_key=session_key,
                content=answer,
                delivery_target=delivery_target,
            )
        finally:
            async with self._state_lock:
                self._delivery_attempted.discard(group_id)
        if delivery.status == "failed":
            log.warning(
                "background_completion.origin_answer_not_delivered",
                session_key=session_key,
                task_id=task_id,
                error_class=delivery.error_class,
            )

    async def emit_wake_dropped(
        self, parent_session_key: str, parent_task_id: str | None, reason: str
    ) -> None:
        """The durable outbox gave up on this group's wake: report it failed.

        The chat the parent answers in got no completion notice (the wake turn
        was to answer it), so it is told, in fixed words, that no answer comes.
        """

        if not parent_task_id:
            return
        group_id = self.group_id(parent_session_key, parent_task_id)
        parent = await _get_session(self._session_manager, parent_session_key)
        delivery: _DeliveryResult | None = None
        # A subagent parent answers nobody's chat: it is reported to its own
        # parent instead, whose answer is the one the chat gets.
        if parent is not None and not getattr(parent, "spawned_by", None):
            delivery = await self._deliver_channel_final(
                group_id=group_id,
                parent_session_key=parent_session_key,
                content=WAKE_FAILED_NOTICE,
                delivery_target=self._delivery_targets.get(group_id)
                or await _delivery_target_behind_wakes(self._session_manager, parent_task_id)
                or _delivery_target_from_fields(
                    channel_name=getattr(parent, "last_channel", None),
                    channel_id=getattr(parent, "last_to", None),
                    thread_id=getattr(parent, "last_thread_id", None),
                ),
            )
        await self._emit_terminal_failure(
            parent_session_key=parent_session_key,
            parent_task_id=parent_task_id,
            synthesis_task_id=None,
            error_class="ParentWakeDropped",
            error_message=f"the parent wake was not delivered ({reason})",
            delivery=delivery,
        )

    async def drain(self, *, timeout: float | None = 30.0) -> None:
        deadline = None
        if timeout is not None:
            deadline = asyncio.get_running_loop().time() + timeout
        while True:
            tasks = await self._snapshot_watch_tasks()
            if not tasks:
                return
            wait_timeout = None
            if deadline is not None:
                wait_timeout = max(0.0, deadline - asyncio.get_running_loop().time())
                if wait_timeout <= 0:
                    log.warning("background_completion.drain_timeout", remaining=len(tasks))
                    return
            try:
                _done, pending = await asyncio.wait(tasks, timeout=wait_timeout)
            except ValueError:
                return
            if pending:
                log.warning(
                    "background_completion.drain_timeout",
                    remaining=len(pending),
                )
                return

    async def close(self, *, timeout: float | None = 30.0) -> None:
        async with self._state_lock:
            self._closing = True
        await self.drain(timeout=timeout)
        tasks = await self._snapshot_watch_tasks()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        async with self._state_lock:
            self._waiting_groups.clear()
            self._wake_groups.clear()
            self._enqueue_reports.clear()
            self._delivery_attempted.clear()
            self._delivery_targets.clear()
            self._watch_tasks.clear()
            self._closing = True

    async def _snapshot_watch_tasks(self) -> list[asyncio.Task[None]]:
        async with self._state_lock:
            return [task for task in self._watch_tasks if not task.done()]

    def _base_payload(
        self,
        *,
        parent_session_key: str,
        parent_task_id: str,
        status: str,
    ) -> dict[str, Any]:
        return {
            "group_id": self.group_id(parent_session_key, parent_task_id),
            "parent_session_key": parent_session_key,
            "parent_task_id": parent_task_id,
            "status": status,
        }

    async def _enqueue_and_watch_parent_wake(
        self,
        *,
        parent_session_key: str,
        parent_task_id: str,
        payloads: list[dict[str, Any]],
        task_runtime: Any,
        message: str,
        provenance: dict[str, Any],
        delivery_target: _DeliveryTarget | None,
        idempotency_key: str | None = None,
        dispatch_guard: DispatchGuard | None = None,
    ) -> None:
        group_id = self.group_id(parent_session_key, parent_task_id)
        stream_collector = _SynthesisStreamCollector(delivery_target)
        handle: Any = None
        try:
            await self._wait_for_parent_task_to_release(task_runtime, parent_task_id)
            send_kwargs: dict[str, Any] = {
                "provenance": provenance,
                "stream_event_sink": stream_collector,
                # The wake runs under the ceiling of the turn that started
                # the background work, not the session's own envelope.
                "origin_task_id": parent_task_id,
            }
            if idempotency_key:
                send_kwargs["idempotency_key"] = idempotency_key
            async with (dispatch_guard or _always_owed)() as owed:
                if owed:
                    handle = await task_runtime.send(parent_session_key, message, **send_kwargs)
        except Exception as exc:  # noqa: BLE001 - failure becomes a group event.
            # Free the group before reporting: a retry the report schedules
            # must start a new wake, not be taken as already waking.
            async with self._state_lock:
                self._wake_groups.discard(group_id)
                on_enqueue_result = self._enqueue_reports.pop(group_id, None)
            await _report(on_enqueue_result, exc)
            if on_enqueue_result is not None:
                # The outbox retries this wake: the group is not failed (yet).
                # It reports a terminal failure only when it gives up.
                log.info(
                    "background_completion.parent_wake_retrying",
                    parent_session_key=parent_session_key,
                    parent_task_id=parent_task_id,
                    error_class=type(exc).__name__,
                )
                return
            error_class, error_message = sanitize_agent_error(
                {
                    "status": "failed",
                    "terminal_reason": "error",
                    "error_class": type(exc).__name__,
                    "error_message": str(exc),
                },
                fallback_error_class=type(exc).__name__,
                fallback_error_message=str(exc) or "Agent error",
            )
            await self._emit_terminal_failure(
                parent_session_key=parent_session_key,
                parent_task_id=parent_task_id,
                synthesis_task_id=None,
                error_class=error_class,
                error_message=error_message,
            )
            return

        async with self._state_lock:
            on_enqueue_result = self._enqueue_reports.pop(group_id, None)
        await _report(on_enqueue_result, None)
        if not owed:
            await self._evict_group(group_id)
            return
        if getattr(handle, "deduplicated", False) is True:
            # This wake's turn was queued before (a retry after a lost
            # ``delivered`` write): whoever queued it watches it.
            await self._evict_group(group_id)
            return
        synthesis_task_id = getattr(handle, "task_id", None)
        payload = self._base_payload(
            parent_session_key=parent_session_key,
            parent_task_id=parent_task_id,
            status="synthesizing",
        )
        if isinstance(synthesis_task_id, str) and synthesis_task_id:
            payload["synthesis_task_id"] = synthesis_task_id
        payload["child_count"] = len(payloads)
        await self._emit(parent_session_key, "synthesizing", payload)

        if not isinstance(synthesis_task_id, str) or not synthesis_task_id:
            await self._emit_terminal_failure(
                parent_session_key=parent_session_key,
                parent_task_id=parent_task_id,
                synthesis_task_id=None,
                error_class="MissingTaskHandle",
                error_message="parent wake did not return a synthesis task id",
            )
            return

        await self._watch_parent_synthesis(
            parent_session_key=parent_session_key,
            parent_task_id=parent_task_id,
            synthesis_task_id=synthesis_task_id,
            stream_collector=stream_collector,
            delivery_target=delivery_target,
            task_runtime=task_runtime,
        )

    async def _wait_for_parent_task_to_release(
        self,
        task_runtime: Any,
        parent_task_id: str,
    ) -> None:
        wait = getattr(task_runtime, "wait", None)
        if not callable(wait):
            return
        try:
            maybe_result = wait(parent_task_id)
            if inspect.isawaitable(maybe_result):
                await maybe_result
        except Exception:
            log.debug(
                "background_completion.parent_task_wait_failed",
                parent_task_id=parent_task_id,
            )

    async def _wake_turn_handed_on(
        self,
        stream_collector: _SynthesisStreamCollector,
        parent_session_key: str,
        synthesis_task_id: str,
        task_runtime: Any,
        delivery_target: _DeliveryTarget | None = None,
    ) -> bool:
        """Whether a wake turn with no text answers some other way.

        It sent its answer with the ``message`` tool to the chat that
        asked (*delivery_target*), or delegated again: spawned children
        (and possibly yielded to them), whose results come in a later
        wake or notice.
        """
        if stream_collector.handed_on(delivery_target):
            return True
        from agentos.gateway.subagent_announce import spawned_more_work

        try:
            return await spawned_more_work(
                parent_session_key,
                synthesis_task_id,
                task_runtime=task_runtime,
                session_manager=self._session_manager,
            )
        except Exception:  # noqa: BLE001 - unknown: the chat is told, as with no work
            log.warning(
                "background_completion.handed_on_check_failed",
                parent_session_key=parent_session_key,
                synthesis_task_id=synthesis_task_id,
                exc_info=True,
            )
            return False

    async def _watch_parent_synthesis(
        self,
        *,
        parent_session_key: str,
        parent_task_id: str,
        synthesis_task_id: str,
        stream_collector: _SynthesisStreamCollector,
        delivery_target: _DeliveryTarget | None,
        task_runtime: Any,
    ) -> None:
        try:
            record = await task_runtime.wait(synthesis_task_id)
        except Exception as exc:  # noqa: BLE001 - failure becomes a group event.
            error_class, error_message = sanitize_agent_error(
                {
                    "status": "failed",
                    "terminal_reason": "error",
                    "error_class": type(exc).__name__,
                    "error_message": str(exc),
                },
                fallback_error_class=type(exc).__name__,
                fallback_error_message=str(exc) or "Agent error",
            )
            await self._emit_terminal_failure(
                parent_session_key=parent_session_key,
                parent_task_id=parent_task_id,
                synthesis_task_id=synthesis_task_id,
                error_class=error_class,
                error_message=error_message,
            )
            return

        synthesis_status = _status_value(getattr(record, "status", None))
        if synthesis_status != AgentTaskStatus.SUCCEEDED.value:
            delivery: _DeliveryResult | None = None
            if synthesis_status in _UNANSWERED_STATUSES:
                # The chat got no completion notice (the answer was to come
                # from this turn), so it is told the answer is not coming.
                delivery = await self._deliver_channel_final(
                    group_id=self.group_id(parent_session_key, parent_task_id),
                    parent_session_key=parent_session_key,
                    content=WAKE_FAILED_NOTICE,
                    delivery_target=delivery_target,
                )
            await self._emit_terminal_failure(
                parent_session_key=parent_session_key,
                parent_task_id=parent_task_id,
                synthesis_task_id=synthesis_task_id,
                synthesis_status=synthesis_status,
                error_class=_optional_str(getattr(record, "error_class", None)),
                error_message=_optional_str(getattr(record, "error_message", None)),
                delivery=delivery,
            )
            return

        answer = stream_collector.text()
        if not answer.strip():
            answer = ""  # blank is no text
        if stream_collector.silent():
            answer = ""  # it chose to say nothing (``NO_REPLY``): not sent, not a failure
        elif not answer and not await self._wake_turn_handed_on(
            stream_collector,
            parent_session_key,
            synthesis_task_id,
            task_runtime,
            delivery_target,
        ):
            # Succeeded with nothing to say and nothing left to say it: the
            # chat got no completion notice either, so it would hear nothing.
            log.info(
                "background_completion.parent_wake_answered_nothing",
                parent_session_key=parent_session_key,
                parent_task_id=parent_task_id,
                synthesis_task_id=synthesis_task_id,
            )
            answer = WAKE_FAILED_NOTICE
        delivery = await self._deliver_channel_final(
            group_id=self.group_id(parent_session_key, parent_task_id),
            parent_session_key=parent_session_key,
            content=answer,
            delivery_target=delivery_target,
        )
        payload = self._base_payload(
            parent_session_key=parent_session_key,
            parent_task_id=parent_task_id,
            status="done",
        )
        payload.update(
            {
                "synthesis_task_id": synthesis_task_id,
                "synthesis_status": synthesis_status,
                "delivery_status": delivery.status,
            }
        )
        if delivery.error_class:
            payload["delivery_error_class"] = delivery.error_class
        if delivery.error_message:
            payload["delivery_error_message"] = delivery.error_message
        await self._emit(parent_session_key, "done", payload)
        await self._evict_group(self.group_id(parent_session_key, parent_task_id))

    async def _emit_terminal_failure(
        self,
        *,
        parent_session_key: str,
        parent_task_id: str,
        synthesis_task_id: str | None,
        error_class: str | None = None,
        error_message: str | None = None,
        synthesis_status: str | None = None,
        delivery: _DeliveryResult | None = None,
    ) -> None:
        """Report the group failed; *delivery* is that of the fixed notice sent for it."""
        payload = self._base_payload(
            parent_session_key=parent_session_key,
            parent_task_id=parent_task_id,
            status="failed",
        )
        if synthesis_task_id:
            payload["synthesis_task_id"] = synthesis_task_id
        if synthesis_status:
            payload["synthesis_status"] = synthesis_status
        if error_class:
            payload["error_class"] = error_class
        if error_message:
            payload["error_message"] = error_message
        payload["delivery_status"] = delivery.status if delivery else "not_applicable"
        if delivery and delivery.error_class:
            payload["delivery_error_class"] = delivery.error_class
        if delivery and delivery.error_message:
            payload["delivery_error_message"] = delivery.error_message
        if delivery and delivery.status == "failed":
            log.warning(
                "background_completion.failure_notice_not_delivered",
                parent_session_key=parent_session_key,
                parent_task_id=parent_task_id,
                error_class=delivery.error_class,
            )
        await self._emit(parent_session_key, "failed", payload)
        await self._evict_group(self.group_id(parent_session_key, parent_task_id))

    async def _deliver_channel_final(
        self,
        *,
        group_id: str,
        parent_session_key: str,
        content: str,
        delivery_target: _DeliveryTarget | None,
    ) -> _DeliveryResult:
        if not content:
            return _DeliveryResult("not_applicable")

        if delivery_target is None:
            return _DeliveryResult("not_applicable")
        channel_name = delivery_target.channel_name
        channel_id = delivery_target.channel_id
        thread_id = delivery_target.thread_id
        if not channel_name or not (channel_id or thread_id):
            return _DeliveryResult("not_applicable")

        async with self._state_lock:
            if group_id in self._delivery_attempted:
                return _DeliveryResult("sent")
            self._delivery_attempted.add(group_id)

        channel_manager = self._channel_manager_ref()
        get_channel = getattr(channel_manager, "get", None)
        if not callable(get_channel):
            return _DeliveryResult(
                "failed",
                "ChannelManagerUnavailable",
                "channel manager is unavailable",
            )
        adapter = get_channel(channel_name)
        if adapter is None:
            return _DeliveryResult(
                "failed",
                "ChannelUnavailable",
                f"channel {channel_name!r} is unavailable",
            )

        message = _build_channel_message(
            channel_name=channel_name,
            channel_id=channel_id,
            thread_id=thread_id,
            content=content,
        )
        try:
            await adapter.send(message)
        except Exception as exc:  # noqa: BLE001 - delivery failure is reported, not raised.
            return _DeliveryResult("failed", type(exc).__name__, str(exc))
        return _DeliveryResult("sent")

    async def _emit(self, session_key: str, phase: TaskGroupPhase, payload: dict[str, Any]) -> None:
        if self._event_emitter is None:
            return
        try:
            await self._event_emitter(session_key, f"session.event.task_group.{phase}", payload)
        except Exception:
            log.debug(
                "background_completion.emit_failed",
                session_key=session_key,
                phase=phase,
            )

    async def _evict_group(self, group_id: str) -> None:
        async with self._state_lock:
            self._waiting_groups.discard(group_id)
            self._wake_groups.discard(group_id)
            self._delivery_attempted.discard(group_id)
            self._delivery_targets.pop(group_id, None)


async def _get_session(session_manager: Any, session_key: str) -> Any | None:
    get_session = getattr(session_manager, "get_session", None)
    if not callable(get_session):
        return None
    try:
        return await get_session(session_key)
    except Exception:
        return None


async def _capture_delivery_target(
    *,
    session_manager: Any,
    task_runtime: Any,
    parent_session_key: str,
    parent_task_id: str,
) -> _DeliveryTarget | None:
    """The chat a turn of *parent_task_id*'s group answers; ``None`` at the console.

    A wake turn runs on the session's last route, which another chat may have
    left: it answers the chat that began the work, also when a restart cut it
    short and it was resumed. So does a turn that is over, whose own route only
    its task record still has.
    """
    envelope = _parent_envelope(task_runtime, parent_task_id)
    from agentos.gateway.subagent_announce import turn_it_carries_on

    if envelope is None or turn_it_carries_on(getattr(envelope, "input_provenance", None)):
        began = await _delivery_target_behind_wakes(session_manager, parent_task_id)
        if began is not None:
            return began
    if _answers_at_the_console(envelope):
        # The console shows the wake's answer itself: there is no channel to
        # send it to, and none to report a failed delivery for.
        return None
    return _delivery_target_from_envelope(envelope) or await _delivery_target_from_session(
        session_manager, parent_session_key
    )


async def _delivery_target_behind_wakes(
    session_manager: Any, parent_task_id: str
) -> _DeliveryTarget | None:
    from agentos.gateway.subagent_announce import chat_behind_wakes

    chat = await chat_behind_wakes(parent_task_id, session_manager=session_manager)
    if chat is None:
        return None
    channel_name, channel_id, thread_id = chat
    return _delivery_target_from_fields(
        channel_name=channel_name, channel_id=channel_id, thread_id=thread_id
    )


def _parent_envelope(task_runtime: Any, parent_task_id: str) -> Any | None:
    tasks = getattr(task_runtime, "_tasks", None)
    runtime_task = tasks.get(parent_task_id) if isinstance(tasks, dict) else None
    return getattr(runtime_task, "envelope", None)


def _answers_at_the_console(envelope: Any | None) -> bool:
    """Whether *envelope* is a Web, desktop or CLI turn with no channel to reply to."""
    source_kind = getattr(getattr(envelope, "source_kind", None), "value", None)
    reply_target = getattr(envelope, "reply_target", None)
    return source_kind in ("web", "cli") and getattr(reply_target, "kind", None) != "channel"


def _delivery_target_from_envelope(envelope: Any | None) -> _DeliveryTarget | None:
    if envelope is None:
        return None
    reply_target = getattr(envelope, "reply_target", None)
    if getattr(reply_target, "kind", None) == "channel":
        return _delivery_target_from_fields(
            channel_name=getattr(reply_target, "channel_name", None),
            channel_id=getattr(reply_target, "to", None),
            thread_id=getattr(reply_target, "thread_id", None),
        )
    return _delivery_target_from_fields(
        channel_name=getattr(envelope, "channel_name", None),
        channel_id=getattr(envelope, "channel_id", None),
        thread_id=getattr(envelope, "thread_id", None),
    )


async def _delivery_target_from_session(
    session_manager: Any,
    parent_session_key: str,
) -> _DeliveryTarget | None:
    parent = await _get_session(session_manager, parent_session_key)
    return _delivery_target_from_fields(
        channel_name=getattr(parent, "last_channel", None),
        channel_id=getattr(parent, "last_to", None),
        thread_id=getattr(parent, "last_thread_id", None),
    )


def _delivery_target_from_fields(
    *,
    channel_name: Any,
    channel_id: Any,
    thread_id: Any,
) -> _DeliveryTarget | None:
    name = _optional_str(channel_name)
    to = _optional_str(channel_id)
    thread = _optional_str(thread_id)
    if not name or not (to or thread):
        return None
    return _DeliveryTarget(channel_name=name, channel_id=to, thread_id=thread)


def _build_channel_message(
    *,
    channel_name: str,
    channel_id: str | None,
    thread_id: str | None,
    content: str,
) -> OutgoingMessage:
    if channel_name == "slack":
        metadata = {"channel": channel_id} if channel_id else {}
        if thread_id:
            return OutgoingMessage(content=content, reply_to=thread_id, metadata=metadata)
        if channel_id:
            return OutgoingMessage(
                content=content,
                reply_to=None,
                metadata={**metadata, "thread_ts": None},
            )
    # A thread id addresses a conversation *inside* a channel, so it cannot
    # stand in for the channel itself. Telegram reads the chat from
    # ``metadata["channel"]`` and takes ``reply_to`` as the forum topic; with
    # the topic alone it treats the topic number as the chat id and the answer
    # never reaches the group. Same rule as
    # ``channel_dispatch._route_envelope_reply_message``; adapters that key on
    # ``reply_to`` (Discord, MS Teams, email) ignore the extra field.
    metadata = {"channel": channel_id} if thread_id and channel_id else {}
    return OutgoingMessage(content=content, reply_to=thread_id or channel_id, metadata=metadata)


def _status_value(value: Any) -> str | None:
    raw = getattr(value, "value", value)
    return raw if isinstance(raw, str) and raw else None


def _optional_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _event_value(event: Any, key: str) -> Any:
    if isinstance(event, dict):
        if key in event:
            return event.get(key)
        payload = event.get("payload")
        if isinstance(payload, dict):
            return payload.get(key)
        return None
    return getattr(event, key, None)


def _event_kind(event: Any) -> str:
    raw = _event_value(event, "kind") or _event_value(event, "event") or _event_value(event, "type")
    raw_text = raw if isinstance(raw, str) and raw else event.__class__.__name__
    if raw_text.startswith("session.event."):
        raw_text = raw_text.removeprefix("session.event.")
    if raw_text.endswith("Event"):
        raw_text = raw_text.removesuffix("Event")
    return raw_text.lower()
