# Gateway contracts

- **RPC methods have a wire contract.** Each handler module `gateway/rpc_<x>.py`
  has `gateway/contract/methods/<x>.py` with `SPECS` (params and result
  models) and `PENDING`. Tests run with `AGENTOS_RPC_CONTRACT=strict`, so a
  specced method whose handler returns (or accepts) a shape its spec does not
  describe fails any test that calls it: change the spec with the handler. A
  method added to `frontend/src/lib/required-methods.ts` or the desktop list
  needs a `PENDING` entry or a spec. A params field
  the handler reads under two spellings (`taskId` / `task_id`) is listed as
  two optional fields; a result lists one spelling, so give a model used as
  both params and result no aliases, or use one model for each.
- **Gateway events have a registry.** Every event name the gateway sends is
  in `gateway/contract/events.py`: a fixed name in `FIXED_EVENTS`, or a
  member of a family (`session.event.<AgentEvent kind>`,
  `task.<AgentTaskStatus>`, `session.event.task_group.<TaskGroupPhase>`). A
  new name goes there in the same change; `tests/test_gateway/test_event_registry.py`
  and strict mode in the suite fail on one that is missing. Include `_events.json` for new events.

Use the [scratch environment](../../AGENTS.md#safety) for schema commands.
After spec or event changes run `uv run python scripts/protocol_schema.py write`
then `uv run python scripts/protocol_schema.py check`.
Inspect JSON under `src/agentos/gateway/contract/schema/` and TypeScript under
`frontend/src/lib/protocol/`. Include generated changes with their sources.
Run the affected handler tests and the frontend and desktop checks for shared types.
