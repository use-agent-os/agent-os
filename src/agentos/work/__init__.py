"""GitHub mentions answered as tickets.

An allowed person mentions the agent's GitHub account in an issue or pull
request comment. The event is stored once, a decision is recorded with its
reason, one ticket is opened for the thread, a read-only turn runs, and one
reply is posted back in the thread.

A leaf package: it imports nothing else from ``agentos``. The clock, the
store, the ``gh`` runner and the turn starter are passed in by
``agentos.gateway.work_wiring``.
"""

from __future__ import annotations
