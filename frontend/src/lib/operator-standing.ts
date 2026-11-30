/**
 * What the gateway's hello said about this connection's standing
 * (`auth.operator`, see `operator-proof.ts` for how a console proves itself).
 * Kept apart from the secret's storage so the initial bundle, which only needs
 * the storage, does not carry it.
 */
import { create } from 'zustand'

/** What the gateway's hello said about this connection (`auth.operator`). */
export interface OperatorStanding {
  /** A hello has been read: false before the first handshake, and on a gateway that predates it. */
  known: boolean
  /** The connection is the operator's: it may decide proposals and edit agents. */
  proved: boolean
  /** Why not: `unbound` (no or a stale secret), `window` (an agent command is running), … */
  via: string | null
  /** The console presented a secret (so `unbound` means it was not accepted). */
  presented: boolean
}

export const useOperatorStanding = create<OperatorStanding>(() => ({
  known: false,
  proved: false,
  via: null,
  presented: false,
}))

/** Record the standing from a hello frame; a gateway without the field leaves it unknown. */
export function noteOperatorHello(hello: unknown): void {
  const op = (hello as { auth?: { operator?: Partial<OperatorStanding> } } | null)?.auth?.operator
  useOperatorStanding.setState(
    op && typeof op.proved === 'boolean'
      ? {
          known: true,
          proved: op.proved,
          via: typeof op.via === 'string' ? op.via : null,
          presented: op.presented === true,
        }
      : { known: false, proved: false, via: null, presented: false },
  )
}

/** What the console should tell the user about its standing. */
export type UnlockState =
  /** The gateway accepted this connection as the operator. */
  | 'proved'
  /** No secret was presented: ask for one. */
  | 'needs-secret'
  /** A secret was presented and not accepted (it rotates at every gateway boot). */
  | 'rejected'
  /** An agent command is running, so the gateway trusts nobody until it ends. */
  | 'busy'
  /** No hello yet. */
  | 'unknown'

export function unlockState(s: OperatorStanding): UnlockState {
  if (!s.known) return 'unknown'
  if (s.proved) return 'proved'
  if (s.via === 'window') return 'busy'
  return s.presented ? 'rejected' : 'needs-secret'
}
