"""How sessions reach, message and answer one another.

One package for the rules and mechanics that used to be spread over the
session tools, the gateway RPCs and the coding-harness tools:

* :mod:`~agentos.session_messaging.policy` -- who may read, message or drive
  which session (``[session_access]``, ``subagents.allow_agents``);
* :mod:`~agentos.session_messaging.queue_modes` -- how a message joins a
  session that is busy (follow-up, steer, interrupt);
* :mod:`~agentos.session_messaging.service` -- sending a message to a session;
* :mod:`~agentos.session_messaging.outbox` -- durable delivery of a turn's
  result to another session;
* :mod:`~agentos.session_messaging.errors` -- what the package refuses.

The package is a leaf: it imports nothing else from ``agentos``. The task
runtime, the session manager, storage, the session key rules and a description
of the caller are handed in. Tools, RPC handlers and the CLI are thin adapters
over it (:mod:`agentos.tools.session_access` is the tools').
"""
