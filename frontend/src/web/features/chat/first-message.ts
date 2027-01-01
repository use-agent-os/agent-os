// The message that started a session on `/new`, for the chat that opens next: it is there
// in the first drawing of the chat, not once the history has come. Kept in memory and
// given up when the chat is open, so a reload shows what the gateway has.
import { initialTranscript, reduce } from './model/reducer'
import type { TranscriptState } from './model/types'

export interface FirstMessage {
  sessionKey: string
  text: string
  attachments?: unknown[]
  idempotencyKey: string
  runId?: string
  at: number
}

let first: FirstMessage | null = null

export function handOver(message: FirstMessage | null): void {
  first = message
}

export const hasFirst = (sessionKey: string | null) =>
  first !== null && first.sessionKey === sessionKey

/** The transcript a chat opens with: that message, sent and accepted, or nothing yet. */
export function openingTranscript(sessionKey: string | null): TranscriptState {
  const empty = initialTranscript()
  if (!first || !hasFirst(sessionKey)) return empty
  const { text, attachments, idempotencyKey, runId, at } = first
  const sent = reduce(empty, {
    ...{ type: 'optimisticSend', text, attachments, idempotencyKey, at },
  })
  return reduce(sent, { type: 'sendAccepted', idempotencyKey, at, runId })
}
