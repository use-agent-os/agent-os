/**
 * The request waiting for the user's passkey, if any.
 *
 * A paired browser signs each write with its passkey (`passkey-request.ts`).
 * Before the passkey is asked, the console shows what is about to be signed
 * and waits for a tap; this store is that question. It is kept apart from
 * the signer and the sheet so the shell can watch it without loading either.
 */
import { create } from 'zustand'

/** One signed value, as plain text: where it sits in the params, and what it is. */
export interface SignRow {
  path: string
  value: string
}

export interface SignPrompt {
  /** The RPC method the signature is for. */
  method: string
  /**
   * The terms in words, one per line, when the console has words for this
   * request (`sign-terms.ts`): an approval's order, mandate or trigger read
   * from the text its digest covers, a pairing code, a key export. Null for
   * a request it has none for; `rows` are shown then.
   */
  lines: string[] | null
  /** Every value the signature covers, as sent. Text, never markup. */
  rows: SignRow[]
  /** Names of the passwords or keys sent beside the signed params: bound to the signature, not shown. */
  secrets: string[]
  /**
   * `preparing`: no challenge is held yet, a tap could not go straight to
   * the passkey; `ready`; `asking`: the passkey prompt is up.
   */
  phase: 'preparing' | 'ready' | 'asking'
  /** Why the last tap signed nothing; the sheet stays open for another. */
  problem: 'dismissed' | 'failed' | null
  /** Ask the passkey. Call it straight from the tap, with nothing awaited before. */
  confirm: () => void
  /** Sign nothing; the request is not sent. */
  cancel: () => void
}

export const useSignPrompt = create<{ prompt: SignPrompt | null }>(() => ({ prompt: null }))
