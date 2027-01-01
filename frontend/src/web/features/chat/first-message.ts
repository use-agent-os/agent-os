// The message that started a session on `/new`, for the chat that opens next: it is there
// in the chat's first frame, as any message one has just sent, not once history has come.
// Kept in memory and taken once, so a reload shows what the gateway has.

export interface FirstMessage {
  sessionKey: string
  text: string
  attachments?: unknown[]
  idempotencyKey: string
  runId?: string
}

let first: FirstMessage | null = null

export function handOver(message: FirstMessage): void {
  first = message
}

export function takeFirst(sessionKey: string): FirstMessage | null {
  const message = first?.sessionKey === sessionKey ? first : null
  first = null
  return message
}
