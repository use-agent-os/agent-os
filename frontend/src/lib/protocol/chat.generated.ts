// Generated from src/agentos/gateway/contract/methods/chat.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

export type ChatAbortParams = {
  sessionKey?: string | null
  taskId?: string | null
  task_id?: string | null
  source?: string | null
}

export type ChatAbortResult = {
  sessionKey: string
  aborted: boolean | string[]
  ok?: boolean | null
  key?: string | null
  children_aborted?: string[] | null
  withdrawn?: boolean | null
  delivered?: boolean | null
  task_id?: string | null
  removed_message_id?: string | null
}

export type ChatEntryParams = {
  sessionKey?: string | null
  entryId?: number | string | null
  entry_id?: number | string | null
}

export type ChatEntryResult = {
  sessionKey: string
  entry_id: number | string
  byte_size: number
  message: ChatMessage
}

/** One display-ready transcript row (``agentos.chat.history``). */
export type ChatMessage = {
  id?: string | null
  message_id?: string | null
  role: string
  text: string | boolean | number | unknown[] | Record<string, unknown> | null
  timestamp?: number | string | null
  transcript_id?: number | string | null
  has_thinking?: boolean | null
  attachments?: unknown
  artifacts?: unknown[] | null
  tool_calls?: unknown[] | null
  usage?: Record<string, unknown> | null
  model?: string | null
  input_tokens?: number | null
  output_tokens?: number | null
  cost_usd?: number | null
  split_from?: string | null
  idempotency_key?: string | null
  placeholder?: boolean | null
  truncated?: boolean | null
  byte_size?: number | null
  entry_id?: number | string | null
}

export type ChatHistoryParams = {
  sessionKey?: string | null
  limit?: number | string | null
  before?: string | null
  after?: string | null
  delta_cursor?: string | null
  deltaCursor?: string | null
  includeCanonical?: boolean | string | number | null
  includeSummaries?: boolean | string | number | null
}

export type ChatHistoryResult = {
  messages: ChatMessage[]
  has_more: boolean
  newest_cursor: string | null
  loaded_count: number
  canonical_available: boolean
  kind?: 'delta' | 'reset' | null
  oldest_cursor?: string | null
  history_scope?: 'complete' | 'latest_window' | 'compacted' | null
  page_size?: number | null
  compaction_summaries?: CompactionSummary[] | null
  in_flight_run?: InFlightRun | null
  pending_inputs?: PendingInput[] | null
}

/** One compaction's summary (``agentos.session.models.SessionSummary``). */
export type CompactionSummary = {
  id?: number | null
  compaction_id?: string | null
  compaction_index?: number | null
  trigger_reason?: string | null
  summary_text: string
  summary_format: string
  coverage_status: string
  removed_count?: number | null
  kept_count?: number | null
  covered_through_id?: number | null
  created_at?: number | null
}

/** The session's running turn (``session_streams.in_flight_snapshot``). */
export type InFlightRun = {
  run_id?: string | null
  task_id?: string | null
  status?: string | null
  started_at?: number | string | null
  through_stream_seq?: number | null
  text?: string | null
  text_truncated?: boolean | null
  events?: Record<string, unknown>[] | null
}

/** A message queued behind the running turn (``TaskRuntime.pending_inputs``). */
export type PendingInput = {
  task_id: string
  queue_mode?: string | null
  text: string
  text_truncated?: boolean | null
  queued_at?: number | null
  attachments: number
  steer?: boolean | null
  message_id?: string | null
}

export type ChatInjectParams = {
  sessionKey: string | null
  role: 'user' | 'assistant' | 'system'
  content: unknown
}

export type ChatInjectResult = {
  ok: boolean
  sessionKey: string
}

export type ChatSendParams = {
  sessionKey?: string | null
  message: string
  intent?: string | null
  attachments?: Record<string, unknown>[] | null
  displayText?: string | null
  idempotency_key?: string | null
  idempotencyKey?: string | null
  queueMode?: string | null
  queue_mode?: string | null
  noMemoryCapture?: boolean | string | number | null
  no_memory_capture?: boolean | string | number | null
  inputProvenance?: Record<string, unknown> | null
  input_provenance?: Record<string, unknown> | null
  inputProvenanceKind?: string | null
  input_provenance_kind?: string | null
  provenance_kind?: string | null
  runKind?: string | null
  run_kind?: string | null
}

/** ``ok`` and ``sessionKey``, merged over the ``sessions.send`` answer. */
export type ChatSendResult = {
  ok: boolean
  sessionKey: string
  instant_accept?: boolean | null
  status?: string | null
  key?: string | null
  task_id?: string | null
  queue_mode?: string | null
  steer_fallback?: string | null
}

export type SessionParams = {
  sessionKey?: string | null
}

export type ChatSuggestNextResult = {
  text: string | null
}

export type ChatThinkingParams = {
  sessionKey?: string | null
  messageId?: string | null
  message_id?: string | null
}

export type ChatThinkingResult = {
  sessionKey: string
  messageId: string
  reasoning: string | null
}

/** The methods `contract/methods/chat.py` specifies. */
export type ChatMethods = {
  'chat.abort': { params: ChatAbortParams; result: ChatAbortResult }
  'chat.entry': { params: ChatEntryParams; result: ChatEntryResult }
  'chat.history': { params: ChatHistoryParams; result: ChatHistoryResult }
  'chat.inject': { params: ChatInjectParams; result: ChatInjectResult }
  'chat.send': { params: ChatSendParams; result: ChatSendResult }
  'chat.suggestNext': { params: SessionParams; result: ChatSuggestNextResult }
  'chat.thinking': { params: ChatThinkingParams; result: ChatThinkingResult }
}
