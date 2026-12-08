// Generated from src/agentos/gateway/contract/methods/: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

import type { BuiltinsMethods } from './builtins.generated'
import type { ChatMethods } from './chat.generated'
import type { CommandsMethods } from './commands.generated'
import type { ModelsMethods } from './models.generated'

/** Every method that has a spec → its `{ params; result }`. */
export type RpcMethods =
  & BuiltinsMethods
  & ChatMethods
  & CommandsMethods
  & ModelsMethods
