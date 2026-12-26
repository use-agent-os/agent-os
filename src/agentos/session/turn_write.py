"""A turn's permission to write its reply row, checked inside the store's transaction.

A turn that is stopped while its reply is being written gives the write a
bounded time and then moves on (``ReplyPersistence``). The write it leaves
behind may be a statement already handed to the database thread, which no
cancel reaches: it would complete whenever the store comes back, after the
next turn had read the transcript and written its own rows. The row's
identity keeps it from being stored twice; nothing kept it from being stored
late.

A :class:`TurnWriteToken` closes that. The turn hands one to every write of
its reply, and the store consults it inside the write's transaction:

* :meth:`TurnWriteToken.enter` when the transaction begins, and
* :meth:`TurnWriteToken.seal` right before the commit, with no await in
  between the check and the commit call.

The turn, for its part, calls :meth:`TurnWriteToken.revoke` when it gives up
on the write. Both sides run on the event loop, so exactly one of the two
wins: a revoked token is refused by the store (:class:`TurnWriteRefusedError`,
the transaction is rolled back) and the row can never appear; a sealed token
cannot be revoked any more, and ``revoke`` says so, because the commit has
begun and the row is, or is about to be, durable. Either way the turn knows
what the store will end up holding, without waiting for it.

The token lives in the process, like the write it guards: a write does not
outlive a restart, so neither needs to.
"""

from __future__ import annotations

from typing import Final, Literal

__all__ = [
    "REPLY_NOT_SAVED",
    "REPLY_NOT_SAVED_MESSAGE",
    "TurnWriteRefusedError",
    "TurnWriteToken",
]

#: ``error_class`` of a run that was stopped while its reply was being
#: written and ended without it: the reply the client streamed is not in the
#: transcript and never will be.
REPLY_NOT_SAVED: Final = "reply_not_saved"
REPLY_NOT_SAVED_MESSAGE: Final = (
    "The task was stopped before its reply could be saved. "
    "The reply is not saved in the conversation history."
)

_State = Literal["open", "revoked", "sealed", "committed"]


class TurnWriteRefusedError(Exception):
    """A write was refused because its turn is over (its token was revoked).

    Nothing was stored and nothing will be: the write's transaction was
    rolled back, or never begun. Not a store failure, and not retryable.
    """


class TurnWriteToken:
    """Whether a turn's reply write may still land; see the module docstring."""

    __slots__ = ("_in_store", "_state")

    def __init__(self) -> None:
        self._state: _State = "open"
        self._in_store = False

    def __repr__(self) -> str:
        return f"TurnWriteToken(state={self._state!r}, in_store={self._in_store})"

    # -- the turn's side ----------------------------------------------------

    def revoke(self) -> bool:
        """The turn is over: no write under this token may land from now on.

        Returns ``True`` when the token is revoked (now or before). Returns
        ``False`` when it is too late: the store sealed the token, so the
        row is committed or its commit is under way, and it stays.
        """
        if self._state == "open":
            self._state = "revoked"
        return self._state == "revoked"

    @property
    def revoked(self) -> bool:
        return self._state == "revoked"

    @property
    def sealed(self) -> bool:
        """The store began the commit of a row under this token (or finished it)."""
        return self._state in ("sealed", "committed")

    @property
    def committed(self) -> bool:
        """The store committed a row under this token."""
        return self._state == "committed"

    @property
    def in_store(self) -> bool:
        """A write under this token is inside the store's transaction.

        Such a write must not be cancelled: the statement in flight would
        complete on the database thread without the rollback that belongs to
        it. Revoking is enough, the store then rolls it back itself.
        """
        return self._in_store

    # -- the store's side ---------------------------------------------------

    def enter(self) -> bool:
        """The write's transaction begins. ``False``: the token is revoked."""
        if self._state == "revoked":
            return False
        self._in_store = True
        return True

    def seal(self) -> bool:
        """The commit is next (call with no await before it). ``False``: revoked."""
        if self._state == "revoked":
            return False
        if self._state == "open":
            self._state = "sealed"
        return True

    def leave(self, *, committed: bool | None) -> None:
        """The write's transaction is over; *committed* says how it ended.

        A sealed token whose commit failed (``False``) is open again: the row
        is not stored, and a retry under the same token may store it. One
        whose commit was not seen to its end (``None``: the writer was
        cancelled under it) stays sealed, since the commit may still land.
        """
        self._in_store = False
        if self._state != "sealed" or committed is None:
            return
        self._state = "committed" if committed else "open"
