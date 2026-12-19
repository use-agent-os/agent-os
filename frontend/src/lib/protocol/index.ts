/**
 * The gateway's wire protocol as TypeScript, generated from its contract
 * (src/agentos/gateway/contract/). The `*.generated.ts` files beside this one
 * are written by `uv run python scripts/protocol_schema.py write`, and a test
 * fails when they fall behind the specs. This file is written by hand and
 * does not change when a contract module gains specs.
 *
 * Unknown fields are allowed on the wire both ways: the gateway ignores a
 * field it does not read, and may send one a client does not know yet. The
 * generated types still list only the fields a spec declares, with no
 * index signature, so a misspelt field in an object literal and a read of a
 * field no spec promises are type errors. `WithExtra<T>` opts one value back
 * into arbitrary fields where a caller needs one the spec does not list.
 */
import type { RpcMethods } from './_methods.generated'

export * from './_frames.generated'
export type { RpcMethods }

/** A method that has a spec. Methods without one are called with the untyped `call`. */
export type RpcMethod = keyof RpcMethods

/** What `method` accepts. A field read under two spellings is listed under both. */
export type RpcParams<M extends RpcMethod> = RpcMethods[M]['params']

/** What `method` answers. */
export type RpcResult<M extends RpcMethod> = RpcMethods[M]['result']

/** `T`, plus any field the spec does not list (typed `unknown`). */
export type WithExtra<T> = T & { [field: string]: unknown }
