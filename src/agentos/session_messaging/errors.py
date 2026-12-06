"""What session messaging refuses, in its own terms.

The package raises these; a surface turns them into its own errors (the
session tools into tool errors).
"""

from __future__ import annotations


class SessionMessagingError(Exception):
    """A session could not be reached. The message is safe to show the caller."""


class AccessDeniedError(SessionMessagingError):
    """The caller may not reach the session or the agent."""


class SessionNotFoundError(SessionMessagingError):
    """No session has that key."""


class SessionNotOpenError(SessionMessagingError):
    """The session exists and takes no new messages."""


class QueueFullError(SessionMessagingError):
    """The session has too much work queued to take more."""


class ExchangeLimitError(SessionMessagingError):
    """The exchange is as deep, or holds as many messages, as it may."""


class ControlRefusedError(SessionMessagingError):
    """The caller may not stop that turn or withdraw that message."""


class ReplyToRequesterError(SessionMessagingError):
    """The turn was asked to message the session whose request it is answering."""
