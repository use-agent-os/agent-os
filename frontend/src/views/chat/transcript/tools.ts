// Chat transcript — tool-activity + subagent-disclosure imperative renderer.
// This module is part of the reviewed imperative boundary of the
// chat-view migration (design §2.1): the tool-card / subagent region is ported
// as near-verbatim imperative DOM code (createElement/appendChild/innerHTML)
// from static/js/views/chat.js, NOT reactified. Each function carries the cited
// legacy line range it was ported from.
// Split into two surfaces:
// 1. Pure helpers (top-level exports) — no DOM, no controller state — that
// are unit-tested in isolation (tools.test.ts). These are the sanctioned
// test surface for this task.
// 2. `createToolRenderer(deps)` — a factory the streaming controller composes.
// The DOM builders need controller-internal state (the streaming bubble,
// the segment list, auto-scroll, scroll-to-bottom); those are injected as
// `deps` so the legacy module-globals rebind to the SAME controller fields
// the streaming path mutates. DOM behavior is verified by a live-browser
// sweep (parity matrix), not RTL.

import { t } from '@/i18n'
import '@/i18n/en/chat'
import {
  isBrowserTool,
  isWriteTool,
  toolFilePaths,
  workspacePathLabel,
} from '@/lib/workspace-paths'

import type { StreamEventPayload } from '../types'
import { parseAcpSpawn, type AcpSpawnSpec } from './acp'
import { buildAskCardDOM, parseAskQuestions } from './ask'
import { buildPlanCardDOM, parsePlanFromToolResult } from './plan'

/* ── Constants (ported from chat.js, modernized to vector icon keys) ────── */

export type ToolIconName =
  | 'terminal'
  | 'file-text'
  | 'pen-line'
  | 'search'
  | 'globe'
  | 'folder-open'
  | 'brain-circuit'
  | 'zap'

const TOOL_ICONS: Record<string, ToolIconName> = {
  bash: 'terminal',
  exec_command: 'terminal',
  execute_code: 'terminal',
  read_file: 'file-text',
  skill_view: 'file-text',
  write_file: 'pen-line',
  edit_file: 'pen-line',
  apply_patch: 'pen-line',
  web_search: 'search',
  search: 'search',
  http_request: 'globe',
  web_fetch: 'globe',
  list_files: 'folder-open',
  memory_search: 'brain-circuit',
  memory_store: 'brain-circuit',
}

/** A coding harness reports its tools by ACP kind (`acp:read`, `acp:execute`, …). */
const ACP_KIND_ICONS: Record<string, ToolIconName> = {
  read: 'file-text',
  edit: 'pen-line',
  delete: 'pen-line',
  move: 'folder-open',
  search: 'search',
  execute: 'terminal',
  think: 'brain-circuit',
  fetch: 'globe',
}

export function toolIconName(name: string): ToolIconName {
  if (name.startsWith('acp:')) return ACP_KIND_ICONS[name.slice(4)] || 'zap'
  return TOOL_ICONS[name] || 'zap'
}

function createToolIcon(name: string): HTMLSpanElement {
  const icon = document.createElement('span')
  icon.className = 'chat-tools-icon'
  icon.dataset.icon = toolIconName(name)
  icon.setAttribute('aria-hidden', 'true')
  return icon
}

function createToolName(name: string, input: unknown, title = ''): HTMLSpanElement {
  const label = document.createElement('span')
  label.className = 'chat-tools-name'
  label.textContent = toolDisplayName(name, input, title)
  // The raw name stays reachable when a human title stands in for it.
  if (label.textContent !== (name || 'tool')) label.title = name
  return label
}

/** The human title a payload or segment carries (`title`, or its input's `title`). */
function toolTitle(source: unknown): string {
  const raw = (source as { title?: unknown } | null | undefined)?.title
  return typeof raw === 'string' ? raw.trim() : ''
}

/* ── Pure helpers (unit-tested) ─────────────────────────────────────────── */

// truncate with a single-char ellipsis suffix.
function truncate(s: string, max = 200): string {
  if (!s || s.length <= max) return s || ''
  return s.slice(0, max) + '…'
}

// minimal HTML-entity escape.
function esc(s: string): string {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

// coerce a tool input into a plain object (parse a JSON
// string that starts with `{`), else null.
function toolInputObject(input: unknown): Record<string, unknown> | null {
  if (!input) return null
  if (typeof input === 'object') return input as Record<string, unknown>
  if (typeof input !== 'string') return null
  const trimmed = input.trim()
  if (!trimmed || !trimmed.startsWith('{')) return null
  try {
    const parsed = JSON.parse(trimmed)
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : null
  } catch {
    return null
  }
}

// the trailing path segment.
function basename(path: unknown): string {
  const raw = String(path || '').trim()
  if (!raw) return ''
  const parts = raw.split(/[\\/]+/).filter(Boolean)
  return parts.length ? (parts[parts.length - 1] as string) : raw
}

// publish_artifact target basename (name || path).
// Exported so the artifact renderer (artifacts.ts) reuses this one definition
// rather than duplicating it (DRY — it is the SAME legacy `_publishArtifactTargetName`).
export function publishArtifactTargetName(input: unknown): string {
  const obj = toolInputObject(input)
  if (!obj) return ''
  return basename(obj.name || obj.path)
}

// display name; publish_artifact appends the target basename.
// A coding harness's tool (`acp:<kind>`) reads as its human title ("Read
// src/app.py", "Run pytest -q") when the segment carries one: an explicit
// `title`, or the `title` its input was persisted with (acp/projector.py).
export function toolDisplayName(name: string, input: unknown, title = ''): string {
  if (title.trim()) return title.trim()
  if (name.startsWith('acp:')) {
    const fromInput = toolTitle(toolInputObject(input))
    if (fromInput) return fromInput
  }
  if (name === 'publish_artifact') {
    const target = publishArtifactTargetName(input)
    if (target) return `${name} - ${target}`
  }
  return name || 'tool'
}

// control-plane tools are hidden from the transcript.
export function isControlPlaneToolName(name: string): boolean {
  return name === 'router_control'
}

// human duration. NOTE: there is no "ms" branch in the
// legacy source; sub-second values render as `0.Ns` via `.toFixed(1)`.
export function fmtToolDuration(ms: number): string {
  if (!ms || ms < 0) return ''
  const s = ms / 1000
  if (s < 10) return `${s.toFixed(1)}s`
  if (s < 60) return `${Math.round(s)}s`
  return `${Math.floor(s / 60)}m${Math.round(s % 60)}s`
}

// the execution_status object (accepts snake/camel).
function toolExecutionStatus(payload: StreamEventPayload): Record<string, unknown> | null {
  const p = payload as { execution_status?: unknown; executionStatus?: unknown } | undefined
  const status = p && (p.execution_status || p.executionStatus)
  return status && typeof status === 'object' ? (status as Record<string, unknown>) : null
}

// error predicate: execution_status.status ∈
// {error,timeout,cancelled}, else the is_error/isError/error flags.
export function toolResultIsError(payload: StreamEventPayload): boolean {
  const status = toolExecutionStatus(payload)
  if (status && typeof status.status === 'string') {
    return ['error', 'timeout', 'cancelled'].includes(status.status)
  }
  const p = payload as { is_error?: unknown; isError?: unknown; error?: unknown } | undefined
  return !!(p && (p.is_error || p.isError || p.error))
}

// the settled-state CSS class.
function toolResultStateClass(payload: StreamEventPayload): string {
  const status = toolExecutionStatus(payload)
  if (status && status.status === 'success') return 'chat-tools-collapse--success'
  if (status && status.status === 'unknown') return 'chat-tools-collapse--unknown'
  return toolResultIsError(payload) ? 'chat-tools-collapse--error' : 'chat-tools-collapse--success'
}

// truncation flag lives on execution_status.truncated.
export function toolResultIsTruncated(payload: StreamEventPayload): boolean {
  const status = toolExecutionStatus(payload)
  return !!(status && status.truncated)
}

// the displayable result content (result | content | output),
// JSON-stringified when non-string.
function toolResultContent(payload: StreamEventPayload): string {
  if (!payload) return ''
  let raw: unknown = ''
  if (Object.prototype.hasOwnProperty.call(payload, 'result')) {
    raw = (payload as { result?: unknown }).result
  } else if (Object.prototype.hasOwnProperty.call(payload, 'content')) {
    raw = (payload as { content?: unknown }).content
  } else if (Object.prototype.hasOwnProperty.call(payload, 'output')) {
    raw = (payload as { output?: unknown }).output
  }
  if (typeof raw === 'string') return raw
  const rendered = JSON.stringify(raw, null, 2)
  return rendered == null ? '' : rendered
}

// resolve the search provider from a payload/segment or the
// JSON-ish result content.
function toolResultProvider(payloadOrSegment: StreamEventPayload, content: string): string {
  const p = payloadOrSegment as
    { provider?: unknown; search_provider?: unknown; searchProvider?: unknown } | undefined
  const direct = p?.provider || p?.search_provider || p?.searchProvider
  if (direct) return String(direct)
  if (!content) return ''
  try {
    const parsed = JSON.parse(content) as { provider?: unknown }
    return parsed.provider ? String(parsed.provider) : ''
  } catch {
    const match = String(content).match(/"provider"\s*:\s*"([^"]+)"/)
    return match ? (match[1] ?? '') : ''
  }
}

// parse a subagent_completion payload, else null.
export function parseSubagentCompletion(
  text: string,
): (Record<string, unknown> & { type: 'subagent_completion' }) | null {
  try {
    const parsed = JSON.parse(text) as { type?: unknown }
    if (parsed && parsed.type === 'subagent_completion') {
      return parsed as Record<string, unknown> & { type: 'subagent_completion' }
    }
  } catch {
    // Not a subagent completion payload.
  }
  return null
}

// parse memory_search source rows (max 6).
interface MemorySourceRow {
  index: string
  path: string
  source: string
  lines: string
  citation: string
}
function memorySearchSourceRows(content: string): MemorySourceRow[] {
  if (!content || typeof content !== 'string') return []
  const rows: MemorySourceRow[] = []
  const pattern =
    /^\[(\d+)\]\s+(.+?)\s+\(source:\s*([^;]+);\s*lines\s+([^;]+);\s*citation:\s*([^;]+);/
  for (const line of content.split('\n')) {
    const match = line.match(pattern)
    if (!match) continue
    rows.push({
      index: match[1] ?? '',
      path: match[2] ?? '',
      source: match[3] ?? '',
      lines: match[4] ?? '',
      citation: match[5] ?? '',
    })
    if (rows.length >= 6) break
  }
  return rows
}

// memory_search source-badge DOM.
function buildMemorySearchSourceDOM(content: string): HTMLElement | null {
  const rows = memorySearchSourceRows(content)
  if (!rows.length) return null

  const wrap = document.createElement('div')
  wrap.className = 'chat-memory-sources'
  for (const row of rows) {
    const item = document.createElement('div')
    item.className = 'chat-memory-source'

    const badge = document.createElement('span')
    badge.className = 'chat-memory-source-badge chat-memory-source-badge--' + row.source
    badge.textContent = row.source
    item.appendChild(badge)

    const cite = document.createElement('span')
    cite.className = 'chat-memory-source-citation'
    cite.textContent = row.citation || row.path + '#L' + row.lines
    item.appendChild(cite)
    wrap.appendChild(item)
  }
  return wrap
}

/* ── Summary-status helpers ─────────────────────────── */

// running renders no text; settled rows show a duration.
function visibleToolSummaryStatus(status: string, durationMs: number): string {
  if (status === 'success' || status === 'error') return fmtToolDuration(durationMs)
  return ''
}

// write the status glyph state + visible text onto the span.
function applyToolSummaryStatus(statusSpan: HTMLElement, status: string, durationMs = 0): void {
  const visibleStatus = visibleToolSummaryStatus(status || '', durationMs | 0)
  statusSpan.dataset.status = status || ''
  statusSpan.textContent = visibleStatus
  statusSpan.hidden = false
  statusSpan.setAttribute('aria-live', 'polite')
  const accessibleStatus =
    status === 'running'
      ? t('chat.toolRunning')
      : status === 'success'
        ? visibleStatus
          ? `Completed in ${visibleStatus}`
          : t('chat.toolCompleted')
        : status === 'error'
          ? visibleStatus
            ? `Failed in ${visibleStatus}`
            : t('chat.toolFailed')
          : status === 'unknown'
            ? t('chat.toolUnknownStatus')
            : ''
  if (accessibleStatus) statusSpan.setAttribute('aria-label', accessibleStatus)
  else statusSpan.removeAttribute('aria-label')
}

// ensure + update the summary status span on a details el.
function setToolSummaryStatus(details: HTMLElement | null, status: string, durationMs = 0): void {
  if (!details) return
  const summary = details.querySelector('.chat-tools-summary')
  if (!summary) return
  let statusSpan = summary.querySelector<HTMLElement>('.chat-tools-status')
  if (!statusSpan) {
    statusSpan = document.createElement('span')
    statusSpan.className = 'chat-tools-status'
    summary.appendChild(statusSpan)
  }
  applyToolSummaryStatus(statusSpan, status || '', durationMs | 0)
}

/* ── Provider-badge helpers ───────────────────────────── */

// trim the provider label.
function normalizeProvider(provider: unknown): string {
  return String(provider || '').trim()
}

// inject / update the search-provider badge on a summary.
function injectProviderBadge(summary: Element | null, providerRaw: string): void {
  const provider = normalizeProvider(providerRaw)
  if (!summary || !provider) return
  let badge = summary.querySelector<HTMLElement>('.chat-tool-provider')
  if (!badge) {
    badge = document.createElement('span')
    badge.className = 'chat-tool-provider'
    const status = summary.querySelector('.chat-tools-status')
    summary.insertBefore(badge, status)
  }
  badge.textContent = provider
  badge.title = t('chat.toolSearchProvider', { provider })
}

/* ── DOM lookup helpers ─────────────────────────────── */

// find a tool <details> by tool_use_id under a root.
function findToolDetailsById(root: Element | null, toolId: string): HTMLElement | null {
  if (!root || !toolId) return null
  return (
    Array.from(root.querySelectorAll<HTMLElement>('[data-tool-id]')).find(
      (el) => el.getAttribute('data-tool-id') === toolId,
    ) || null
  )
}

// find a rendered tool-result block by tool_use_id.
function findToolResultById(root: Element | null, toolId: string): HTMLElement | null {
  if (!root || !toolId) return null
  return (
    Array.from(root.querySelectorAll<HTMLElement>('[data-tool-result-for]')).find(
      (el) => el.getAttribute('data-tool-result-for') === toolId,
    ) || null
  )
}

/* ── Tool-row actions ──────────────────────────────────────────────────── */

/** "Open in Files": the path as the model typed it, and the button pressed (to return focus to). */
export type WorkspacePathOpen = (path: string, opener: HTMLElement) => void
/** "Open in Browser": the button pressed (to return focus to). */
export type BrowserOpen = (opener: HTMLElement) => void

/**
 * What a console hands over to put actions on finished tool rows
 * (`useTranscript`'s `onOpenWorkspacePath` / `onOpenBrowser`). Absent → no button.
 */
export interface ToolRowActions {
  /** "Open in Files": one button per workspace path the call names (at most five). */
  openWorkspacePath?: WorkspacePathOpen | null
  /** "Open in Browser": once per assistant message, on its latest finished browser-tool row. */
  openBrowser?: BrowserOpen | null
}

/** The class of the line a finished row's actions sit on, right after its `<details>`. */
const ROW_ACTIONS_CLASS = 'chat-tool-actions'

/** The action line that belongs to `details`, if it has one. */
function rowActionsOf(details: Element): HTMLElement | null {
  const next = details.nextElementSibling
  return next instanceof HTMLElement && next.classList.contains(ROW_ACTIONS_CLASS) ? next : null
}

/**
 * Swap a tool row for the card that stands in its place (a harness run
 * card), taking its action line with it so no line is left without a row.
 */
function replaceToolRow(details: Element, card: Element): void {
  rowActionsOf(details)?.remove()
  details.replaceWith(card)
}

/** The chip that offers the Browser tab. */
const BROWSER_CHIP = '.chat-tool-open[data-tool-action="open-browser"]'

/** The assistant message a tool row belongs to: Open in Browser is offered once per message. */
function messageOf(details: Element): Element | null {
  return details.closest('.msg-body') ?? details.parentElement
}

/** `b` comes after `a` in document order. */
function follows(a: Node, b: Node): boolean {
  return (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0
}

/**
 * Take Open in Browser off the rows of `message` before `details`: the chip
 * moves to the latest finished browser row. A line left with no chip goes.
 */
function dropEarlierBrowserChips(message: Element, details: Element): void {
  for (const chip of message.querySelectorAll(BROWSER_CHIP)) {
    if (!follows(chip, details)) continue
    const line = chip.closest(`.${ROW_ACTIONS_CLASS}`)
    chip.remove()
    if (line && !line.querySelector('.chat-tool-open')) line.remove()
  }
}

function rowActionButton(
  action: string,
  text: string,
  kind: 'file' | 'directory' | 'browser',
): HTMLButtonElement {
  const button = document.createElement('button')
  button.type = 'button'
  button.className = 'chat-tool-open'
  button.dataset.toolAction = action
  if (kind !== 'file') button.dataset.kind = kind
  const label = document.createElement('span')
  label.textContent = text
  button.appendChild(label)
  return button
}

/* ── Injected controller dependencies ───────────────────────────────────── */

/**
 * The controller-internal surface the DOM builders bind against. These rebind
 * the legacy module-globals to the SAME fields the streaming path mutates, so
 * tool cards land inside the live streaming bubble and share its segment list /
 * auto-scroll. Every accessor maps to an existing controller field or method.
 */
export interface ToolRendererDeps {
  /** chat.js `_ensureStreamBubble` (stream.ts ensureStreamBubble). */
  ensureStreamBubble: () => HTMLElement
  /** chat.js `_markVisibleStreamEvent` (stream.ts markVisibleStreamEvent). */
  markVisibleStreamEvent: (kind: string) => void
  /** chat.js `_flushPendingTextSegment` (stream.ts flushPendingTextSegment). */
  flushPendingTextSegment: () => void
  /** chat.js `_newTextSegment` (stream.ts newTextSegment). */
  newTextSegment: () => HTMLElement
  /** chat.js `_scrollToBottom` (stream.ts scrollToBottom). */
  scrollToBottom: () => void
  /** chat.js `_autoScroll` (stream.ts _autoScroll field). */
  getAutoScroll: () => boolean
  /** chat.js `_segments.push` — append a tool segment to the live list. */
  pushSegment: (seg: { type: string; el: HTMLElement }) => void
  /** chat.js `_searchProvider` — the sticky web_search provider (read). */
  getSearchProvider: () => string
  /** chat.js `_setSearchProvider` — remember the resolved provider. */
  setSearchProvider: (provider: string, options?: { refreshRunning?: boolean }) => void
  /** chat.js `_sessionKey` — the active session (subagent parent-session gate). */
  getSessionKey: () => string
  /** chat.js `_addMessage` — append a plain (non-streaming) message row. */
  addMessage: (
    role: string,
    text: string,
    timestamp: number,
    options: Record<string, unknown>,
  ) => HTMLElement | null
  /** chat.js `_messages.push` — record the message for export/reconcile. */
  pushMessage: (message: Record<string, unknown>) => void
  /** chat.js `UI.modal` — open the "View full" result modal. Default: no-op. */
  openModal?: (title: string, html: string, buttons: Array<Record<string, unknown>>) => void
  /**
   * ask_user card → send the composed answer as the next user message
   * (the composer's chat.send path). Returns false when the send did not go
   * out (e.g. the stream is still settling) so the card stays active.
   * Absent → the card renders read-only.
   */
  sendUserAnswer?: (text: string) => boolean
  /**
   * exit_plan_mode card → approve the plan: turn plan mode off via RPC and
   * send the go-ahead as the next user message. Returns false when the
   * approval did not go out yet. Absent → the card renders read-only.
   */
  approvePlan?: () => boolean
  /**
   * sessions_spawn(runtime="acp") → the harness run card (transcript/acp.ts)
   * that replaces the generic tool row. `live`: the result just arrived on
   * the stream; otherwise it is a history reconstruction. Absent, or null
   * returned → the generic row stays.
   */
  harnessCard?: (
    spec: AcpSpawnSpec,
    options: { live: boolean; toolId: string },
  ) => HTMLElement | null
  /**
   * The actions a finished row carries ("Open in Files", "Open in Browser"),
   * read when the row settles and again on click. Absent, or nothing
   * returned → rows carry no `.chat-tool-actions` (the DOM is unchanged).
   */
  toolRowActions?: () => ToolRowActions | null
  /**
   * A live result arrived for a tool that can change workspace files
   * (`isWriteTool`): a Files view refreshes. Never called for history.
   */
  workspaceWrite?: () => void
  /** chat.js `_chatDiag` — the diagnostics ring. Default: no-op. */
  diag?: (event: string, detail: Record<string, unknown>) => void
}

/** A harness run card stands where its tool row was, keyed by the same id. */
function isHarnessCard(el: Element | null): boolean {
  return Boolean(el && el.classList.contains('acp-run'))
}

/* ── Factory ────────────────────────────────────────────────────────────── */

/**
 * Create the tool-activity renderer bound to controller-internal state. The
 * streaming controller composes this and re-exports `appendToolCall` /
 * `appendToolResult` / `settleToolResultCard` / `reconstructToolCalls` /
 * `appendSubagentCompletion` so `useTranscript` can wire the seams to them.
 */
export function createToolRenderer(deps: ToolRendererDeps) {
  const diag = deps.diag ?? (() => {})
  const openModal = deps.openModal ?? (() => {})
  // The full input of each live row, as its tool_use_start carried it: the
  // row itself shows only a preview, and a result does not always repeat it.
  const liveInputs = new WeakMap<Element, unknown>()

  /* ── row actions (Open in Files / Open in Browser) ── */

  // One line right after a settled row's <details>, outside it, so the
  // actions show whether the row is open or closed. Added once per row.
  function attachRowActions(
    details: HTMLElement,
    toolName: string,
    input: unknown,
    failed: boolean,
  ): void {
    const actions = deps.toolRowActions?.()
    if (!actions) return
    // The line is the row's next sibling: a row with no parent has none.
    if (!details.parentElement) return
    if (rowActionsOf(details)) return
    // A failed call names a path that may not exist (a list_dir of a missing
    // folder): no file to open. Open in Browser stays on a browser row.
    const paths =
      actions.openWorkspacePath && !failed
        ? toolFilePaths({ name: toolName, args: toolInputObject(input) })
        : []
    // Open in Browser once per message, on its latest finished browser row:
    // a row before one that already has it gets none.
    const message = messageOf(details)
    const browser =
      Boolean(actions.openBrowser) &&
      isBrowserTool(toolName) &&
      !Array.from(message?.querySelectorAll(BROWSER_CHIP) ?? []).some((chip) =>
        follows(details, chip),
      )
    if (!paths.length && !browser) return

    const line = document.createElement('div')
    line.className = ROW_ACTIONS_CLASS
    const toolId = details.getAttribute('data-tool-id')
    if (toolId) line.dataset.toolActionsFor = toolId
    const list = document.createElement('span')
    list.className = 'chat-tool-actions__list'
    if (paths.length) {
      // "Open in Files" is said once, as a column of its own, so chips that
      // wrap line up under the first one; each chip is the path's last part.
      const groupLabel = t('chat.toolOpenInFiles')
      line.setAttribute('role', 'group')
      line.setAttribute('aria-label', groupLabel)
      const label = document.createElement('span')
      label.className = 'chat-tool-actions__label'
      label.setAttribute('aria-hidden', 'true')
      label.textContent = groupLabel
      line.appendChild(label)
    }
    const kind = toolName === 'list_dir' ? 'directory' : 'file'
    for (const path of paths) {
      // Named relative to the workspace where that needs no request; what is
      // opened is still the path as the model typed it.
      const shown = workspacePathLabel(path)
      const button = rowActionButton('open-file', basename(shown) || shown, kind)
      button.dataset.path = path
      button.title = shown
      button.setAttribute('aria-label', t('chat.toolOpenInFilesPath', { path: shown }))
      button.addEventListener('click', (event) => {
        event.preventDefault()
        event.stopPropagation()
        deps.toolRowActions?.()?.openWorkspacePath?.(path, button)
      })
      list.appendChild(button)
    }
    if (browser) {
      const button = rowActionButton('open-browser', t('chat.toolOpenInBrowser'), 'browser')
      button.addEventListener('click', (event) => {
        event.preventDefault()
        event.stopPropagation()
        deps.toolRowActions?.()?.openBrowser?.(button)
      })
      list.appendChild(button)
    }
    line.appendChild(list)
    details.after(line)
    if (browser && message) dropEarlierBrowserChips(message, details)
  }

  /* ── retitle ──────────────────────────────────────── */

  function retitleToolCallDOM(
    details: HTMLElement | null,
    name: string,
    input: unknown,
    title = '',
  ): void {
    if (!details || !name) return
    const current = details.getAttribute('data-tool-name') || ''
    const shown = details.querySelector('.chat-tools-name')?.textContent || ''
    const next = toolDisplayName(name, input, title)
    // Same tool, same label: nothing to redraw. A title that arrived with the
    // result (an ACP harness's tool) still relabels the row; a payload without
    // one never takes a title back off it.
    if (current === name && (shown === next || next === name)) return
    details.setAttribute('data-tool-name', name)
    const summary = details.querySelector('.chat-tools-summary')
    if (!summary) return
    const providerBadge = summary.querySelector('.chat-tool-provider')
    if (providerBadge) providerBadge.remove()
    const currentStatus = summary.querySelector<HTMLElement>('.chat-tools-status')
    const statusText = currentStatus?.dataset?.status || currentStatus?.textContent || ''
    summary.textContent = ''
    summary.appendChild(createToolIcon(name))
    summary.appendChild(createToolName(name, input, title))
    if (providerBadge) summary.appendChild(providerBadge)
    const statusSpan = document.createElement('span')
    statusSpan.className = 'chat-tools-status'
    applyToolSummaryStatus(statusSpan, statusText)
    summary.appendChild(statusSpan)
  }

  /* ── build tool-call DOM ──────────────────────────── */

  function buildToolCallDOM(
    name: string,
    toolId: string,
    input: unknown,
    isRunning: boolean,
    title = '',
  ): HTMLElement {
    const preview = truncate(
      typeof input === 'string' ? input : JSON.stringify(input || '', null, 2),
      200,
    )

    const details = document.createElement('details')
    details.className = 'chat-tools-collapse' + (isRunning ? ' chat-tools-collapse--running' : '')
    if (toolId) details.setAttribute('data-tool-id', toolId)
    details.setAttribute('data-tool-name', name || 'tool')
    if (isRunning) details.dataset.startedAt = String(Date.now())

    const summary = document.createElement('summary')
    summary.className = 'chat-tools-summary'
    if (isRunning) summary.setAttribute('aria-disabled', 'true')
    // Block expansion while the tool is still running; cleared when state flips
    // to success/error.
    summary.addEventListener('click', (e) => {
      if (details.classList.contains('chat-tools-collapse--running')) e.preventDefault()
    })
    summary.appendChild(createToolIcon(name))
    summary.appendChild(createToolName(name, input, title))
    const statusSpan = document.createElement('span')
    statusSpan.className = 'chat-tools-status'
    applyToolSummaryStatus(statusSpan, isRunning ? 'running' : '')
    summary.appendChild(statusSpan)

    const toolsBody = document.createElement('div')
    toolsBody.className = 'chat-tools-body'

    // Only show input preview if non-empty (arguments may arrive later via
    // tool_use_delta).
    const emptyInputs = ['', '""', '{}', 'null', 'undefined']
    if (preview && !emptyInputs.includes(preview.trim())) {
      const cardInput = document.createElement('div')
      cardInput.className = 'chat-tool-input'
      cardInput.textContent = preview
      toolsBody.appendChild(cardInput)
    }
    details.appendChild(summary)
    details.appendChild(toolsBody)
    return details
  }

  /* ── build tool-result DOM ────────────────────────── */

  function buildToolResultDOM(
    content: string,
    isError: boolean,
    isTruncated = false,
    toolName = '',
  ): HTMLElement | null {
    const preview = truncate(content, 200)
    if (!preview || preview.trim() === '') return null

    const div = document.createElement('div')
    div.className =
      'chat-tool-result' +
      (isError ? ' chat-tool-result--error' : '') +
      (isTruncated ? ' chat-tool-result--warn' : '')

    const previewDiv = document.createElement('div')
    previewDiv.className = 'chat-tool-result-preview'
    previewDiv.textContent = preview
    div.appendChild(previewDiv)

    if (toolName === 'memory_search') {
      const sources = buildMemorySearchSourceDOM(content)
      if (sources) div.appendChild(sources)
    }

    if (content.length > 200) {
      const viewBtn = document.createElement('button')
      viewBtn.className = 'btn btn--sm btn--ghost chat-tool-view-btn'
      viewBtn.type = 'button'
      viewBtn.textContent = t('chat.toolViewFull')
      viewBtn.addEventListener('click', (event) => {
        event.preventDefault()
        event.stopPropagation()
        openModal(
          t('chat.toolResultTitle'),
          '<pre class="chat-tool-result-full">' + esc(content) + '</pre>',
          [{ label: t('common.close'), cls: 'btn-secondary' }],
        )
      })
      div.appendChild(viewBtn)
    }
    return div
  }

  /* ── settle a result card ─────────────────────────── */

  function settleToolResultCard(payload: StreamEventPayload, isError: boolean): HTMLElement | null {
    const toolId = (payload && (payload as { tool_use_id?: string }).tool_use_id) || ''
    if (!toolId) return null
    const bubble = deps.ensureStreamBubble()
    const body = bubble && bubble.querySelector('.msg-body')
    const details = findToolDetailsById(body, toolId)
    if (!details) return null
    if (isHarnessCard(details)) return details
    let toolName =
      (payload as { name?: string; tool_name?: string }).name ||
      (payload as { tool_name?: string }).tool_name ||
      ''
    if (toolName) {
      retitleToolCallDOM(
        details,
        toolName,
        (payload as { arguments?: unknown; input?: unknown }).arguments ||
          (payload as { input?: unknown }).input ||
          '',
        toolTitle(payload),
      )
    }
    toolName = toolName || details.getAttribute('data-tool-name') || ''
    details.classList.remove('chat-tools-collapse--running')
    details.classList.add(toolResultStateClass(payload))
    const startedAt = Number(details.dataset.startedAt || 0)
    const elapsedMs = startedAt ? Date.now() - startedAt : 0
    setToolSummaryStatus(details, isError ? 'error' : 'success', elapsedMs)
    const summary = details.querySelector('.chat-tools-summary')
    if (summary) summary.removeAttribute('aria-disabled')
    return details
  }

  /* ── append a tool call ───────────────────────────── */

  function appendToolCall(payload: StreamEventPayload): void {
    if (!payload) return
    diag('tool_call.append.start', {})
    const name =
      (payload as { name?: string; tool_name?: string }).name ||
      (payload as { tool_name?: string }).tool_name ||
      'tool'
    if (isControlPlaneToolName(name)) {
      diag('tool_call.append.skip_control_plane', { name })
      return
    }
    const rawInput = (payload as { input?: unknown; arguments?: unknown }).input
    const input =
      typeof rawInput === 'string'
        ? rawInput
        : JSON.stringify(rawInput || (payload as { arguments?: unknown }).arguments || '', null, 2)
    const toolId = (payload as { tool_use_id?: string }).tool_use_id || ''

    const bubble = deps.ensureStreamBubble()
    deps.markVisibleStreamEvent('tool_use_start')
    const body = bubble.querySelector('.msg-body')
    const existing = findToolDetailsById(body, toolId)
    if (existing) {
      diag('tool_call.append.reuse_existing', { toolId, name })
      const provider = deps.getSearchProvider()
      if (name === 'web_search' && provider) {
        injectProviderBadge(existing.querySelector('.chat-tools-summary'), provider)
      }
      if (deps.getAutoScroll()) deps.scrollToBottom()
      return
    }

    const details = buildToolCallDOM(name, toolId, input, true, toolTitle(payload))
    liveInputs.set(details, rawInput || (payload as { arguments?: unknown }).arguments || null)
    const provider = deps.getSearchProvider()
    if (name === 'web_search' && provider) {
      injectProviderBadge(details.querySelector('.chat-tools-summary'), provider)
    }
    deps.flushPendingTextSegment()
    if (body) body.appendChild(details)
    deps.pushSegment({ type: 'tool', el: details })

    // Seal the current text segment and start a new one for text after this
    // tool call.
    deps.newTextSegment()

    if (deps.getAutoScroll()) deps.scrollToBottom()
    diag('tool_call.append.done', { toolId, name })
  }

  /* ── append a tool result ─────────────────────────── */

  function appendToolResult(payload: StreamEventPayload): void {
    if (!payload) return
    diag('tool_result.append.start', {})

    const content = toolResultContent(payload)
    const isError = toolResultIsError(payload)
    const toolId = (payload as { tool_use_id?: string }).tool_use_id || ''
    let toolName =
      (payload as { name?: string; tool_name?: string }).name ||
      (payload as { tool_name?: string }).tool_name ||
      ''
    if (isControlPlaneToolName(toolName)) {
      diag('tool_result.append.skip_control_plane', { toolId, toolName })
      return
    }

    const bubble = deps.ensureStreamBubble()
    deps.markVisibleStreamEvent('tool_result')
    const body = bubble.querySelector('.msg-body')

    // Transition tool container from running → success/error and find target
    // container.
    let resultTarget: Element | null = body // default: append to msg-body
    // The settled row and its full input: its actions go last, after the result.
    let settled: { details: HTMLElement; input: unknown } | null = null
    const finishRow = () => {
      if (settled) attachRowActions(settled.details, toolName, settled.input, isError)
    }
    if (toolId) {
      const details = findToolDetailsById(body, toolId)
      if (isHarnessCard(details)) {
        // A replayed/duplicate result for a spawn already drawn as its card.
        diag('tool_result.append.skip_harness_duplicate', { toolId })
        if (deps.getAutoScroll()) deps.scrollToBottom()
        return
      }
      const resolvedName = toolName || (details ? details.getAttribute('data-tool-name') || '' : '')
      if (resolvedName === 'sessions_spawn' && !isError && deps.harnessCard) {
        const spec = parseAcpSpawn(
          (payload as { arguments?: unknown; input?: unknown }).arguments ||
            (payload as { input?: unknown }).input ||
            (details as unknown as { _agentosToolInput?: unknown } | null)?._agentosToolInput,
          content,
        )
        const card = spec ? deps.harnessCard(spec, { live: true, toolId }) : null
        if (card) {
          if (details) {
            replaceToolRow(details, card)
          } else if (body) {
            deps.flushPendingTextSegment()
            body.appendChild(card)
            deps.newTextSegment()
          }
          if (deps.getAutoScroll()) deps.scrollToBottom()
          diag('tool_result.harness_card', { toolId, child: spec?.childKey || '' })
          return
        }
      }
      if (details) {
        if (toolName) {
          retitleToolCallDOM(
            details,
            toolName,
            (payload as { arguments?: unknown; input?: unknown }).arguments ||
              (payload as { input?: unknown }).input ||
              '',
            toolTitle(payload),
          )
        }
        toolName = toolName || details.getAttribute('data-tool-name') || ''
        details.classList.remove('chat-tools-collapse--running')
        details.classList.add(toolResultStateClass(payload))
        const startedAt = Number(details.dataset.startedAt || 0)
        const elapsedMs = startedAt ? Date.now() - startedAt : 0
        setToolSummaryStatus(details, isError ? 'error' : 'success', elapsedMs)
        const summary = details.querySelector('.chat-tools-summary')
        if (summary) summary.removeAttribute('aria-disabled')
        const toolsBody = details.querySelector('.chat-tools-body')
        if (toolsBody) resultTarget = toolsBody
        settled = {
          details,
          input:
            (payload as { arguments?: unknown; input?: unknown }).arguments ||
            (payload as { input?: unknown }).input ||
            liveInputs.get(details) ||
            (details as unknown as { _agentosToolInput?: unknown })._agentosToolInput ||
            null,
        }

        // web_search: add provider badge to collapsible summary (may already be
        // present from running state).
        if (toolName === 'web_search') {
          const provider = toolResultProvider(payload, content)
          if (provider) {
            deps.setSearchProvider(provider, { refreshRunning: false })
            injectProviderBadge(details.querySelector('.chat-tools-summary'), provider)
          }
        }
      }
    }
    if (toolId && findToolResultById(resultTarget, toolId)) {
      finishRow()
      if (deps.getAutoScroll()) deps.scrollToBottom()
      diag('tool_result.append.skip_duplicate', { toolId, toolName })
      return
    }

    // A file-changing tool finished: a Files view refreshes.
    if (isWriteTool(toolName)) deps.workspaceWrite?.()

    // ask_user: render the interactive question card in the bubble body
    // (outside the collapsed tool details). The answer goes out through the
    // injected chat.send path; the turn has already been terminated
    // server-side, so the send lands as the next user message.
    if (toolName === 'ask_user' && !isError) {
      const questions = parseAskQuestions(payload)
      if (questions && body && !body.querySelector(`[data-ask-for="${toolId}"]`)) {
        const askCard = buildAskCardDOM(questions, deps.sendUserAnswer)
        if (toolId) askCard.setAttribute('data-ask-for', toolId)
        deps.flushPendingTextSegment()
        body.appendChild(askCard)
        deps.newTextSegment()
        diag('tool_result.ask_card', { toolId, questions: questions.length })
      }
    }

    // exit_plan_mode: render the plan card with the out-of-band Approve
    // button. Same end-turn contract and same dual-path rendering rule as
    // the ask card (live + reconstruct below).
    if (toolName === 'exit_plan_mode' && !isError) {
      const plan = parsePlanFromToolResult(payload)
      if (plan && body && !body.querySelector(`[data-ask-for="${toolId}"]`)) {
        const planCard = buildPlanCardDOM(plan, deps.approvePlan)
        if (toolId) planCard.setAttribute('data-ask-for', toolId)
        deps.flushPendingTextSegment()
        body.appendChild(planCard)
        deps.newTextSegment()
        diag('tool_result.plan_card', { toolId, planChars: plan.length })
      }
    }

    // Only show result preview if non-empty.
    const resultDiv = buildToolResultDOM(content, isError, toolResultIsTruncated(payload), toolName)
    if (!resultDiv) {
      finishRow()
      if (deps.getAutoScroll()) deps.scrollToBottom()
      diag('tool_result.append.skip_empty_result', { toolId, toolName })
      return
    }

    if (toolId) resultDiv.setAttribute('data-tool-result-for', toolId)
    if (resultTarget) resultTarget.appendChild(resultDiv)
    finishRow()
    if (deps.getAutoScroll()) deps.scrollToBottom()
    diag('tool_result.append.done', { toolId, toolName })
  }

  /* ── reconstruct tool calls from persisted segments ── */

  function reconstructToolCalls(
    bubbleDiv: HTMLElement,
    segments: Array<Record<string, unknown>>,
    render: {
      renderText: (text: string, into: HTMLElement) => void
      stripText: (text: string) => string
    },
  ): void {
    try {
      const body = bubbleDiv.querySelector('.msg-body')
      if (!body) return

      // Clear existing text content (will be re-rendered from segments).
      body.innerHTML = ''

      // Build tool_use_id → tool name/input maps so tool_result segments can
      // look up the name.
      const toolNameById: Record<string, string> = {}
      const toolInputById: Record<string, unknown> = {}
      for (const seg of segments) {
        if (seg.type === 'tool_use' && seg.tool_use_id) {
          toolNameById[String(seg.tool_use_id)] = (seg.name as string) || 'tool'
          toolInputById[String(seg.tool_use_id)] = seg.input || null
        }
      }

      for (const seg of segments) {
        if (seg.type === 'text') {
          const text = render.stripText((seg.text as string) || '').trim()
          if (!text) continue
          const textDiv = document.createElement('div')
          textDiv.className = 'msg-text-seg'
          render.renderText(text, textDiv)
          body.appendChild(textDiv)
        } else if (seg.type === 'tool_use') {
          if (isControlPlaneToolName((seg.name as string) || '')) continue
          if (findToolDetailsById(body, (seg.tool_use_id as string) || '')) continue
          const details = buildToolCallDOM(
            (seg.name as string) || 'tool',
            (seg.tool_use_id as string) || '',
            seg.input || '',
            false,
            toolTitle(seg),
          )
          ;(details as unknown as { _agentosToolInput?: unknown })._agentosToolInput =
            seg.input || null
          body.appendChild(details)
        } else if (seg.type === 'tool_result') {
          const toolId = (seg.tool_use_id as string) || ''
          const isError = toolResultIsError(seg as StreamEventPayload)
          const content = toolResultContent(seg as StreamEventPayload)
          const resultToolName = (seg.name as string) || toolNameById[toolId] || ''
          if (isControlPlaneToolName(resultToolName)) continue

          if (toolId) {
            const details = findToolDetailsById(body, toolId)
            if (isHarnessCard(details)) continue
            if (details && resultToolName === 'sessions_spawn' && !isError && deps.harnessCard) {
              const spec = parseAcpSpawn(seg.input || toolInputById[toolId], content)
              const card = spec ? deps.harnessCard(spec, { live: false, toolId }) : null
              if (card) {
                replaceToolRow(details, card)
                continue
              }
            }
            if (details) {
              retitleToolCallDOM(
                details,
                resultToolName,
                seg.input || toolInputById[toolId] || '',
                toolTitle(seg),
              )
              const withInput = details as unknown as { _agentosToolInput?: unknown }
              withInput._agentosToolInput =
                withInput._agentosToolInput || toolInputById[toolId] || null
              details.classList.remove('chat-tools-collapse--running')
              const stateClass = toolResultStateClass(seg as StreamEventPayload)
              details.classList.add(stateClass)
              setToolSummaryStatus(
                details,
                stateClass === 'chat-tools-collapse--unknown'
                  ? 'unknown'
                  : isError
                    ? 'error'
                    : 'success',
              )
              const toolsBody = details.querySelector('.chat-tools-body')
              const resultTarget = toolsBody || details
              if (findToolResultById(resultTarget, toolId)) continue
              const resultDiv = buildToolResultDOM(
                content,
                isError,
                toolResultIsTruncated(seg as StreamEventPayload),
                resultToolName,
              )
              if (resultDiv) {
                resultDiv.setAttribute('data-tool-result-for', toolId)
                resultTarget.appendChild(resultDiv)
              }

              // web_search: inject provider badge + seed provider from the
              // persisted result.
              if (resultToolName === 'web_search' && content) {
                const provider = toolResultProvider(seg as StreamEventPayload, content)
                if (provider) {
                  deps.setSearchProvider(provider, { refreshRunning: false })
                  injectProviderBadge(details.querySelector('.chat-tools-summary'), provider)
                }
              }
              attachRowActions(
                details,
                resultToolName,
                seg.input || toolInputById[toolId] || withInput._agentosToolInput,
                isError,
              )
            }
          }

          // ask_user: rebuild the interactive question card. The post-stream
          // history resync replaces the live bubble with this reconstruction,
          // so without this branch the card only exists for the seconds
          // between the tool result and the resync. Cards answered in earlier
          // turns are locked afterwards by lockAnsweredAskCards (history.ts).
          if (resultToolName === 'ask_user' && !isError) {
            const questions = parseAskQuestions({
              tool_name: 'ask_user',
              result: content,
            } as StreamEventPayload)
            if (questions && !body.querySelector(`[data-ask-for="${toolId}"]`)) {
              const askCard = buildAskCardDOM(questions, deps.sendUserAnswer)
              if (toolId) askCard.setAttribute('data-ask-for', toolId)
              body.appendChild(askCard)
            }
          }

          // exit_plan_mode: same resync-survival rule as the ask card.
          if (resultToolName === 'exit_plan_mode' && !isError) {
            const plan = parsePlanFromToolResult({
              tool_name: 'exit_plan_mode',
              result: content,
            } as StreamEventPayload)
            if (plan && !body.querySelector(`[data-ask-for="${toolId}"]`)) {
              const planCard = buildPlanCardDOM(plan, deps.approvePlan)
              if (toolId) planCard.setAttribute('data-ask-for', toolId)
              body.appendChild(planCard)
            }
          }
        }
      }
    } catch {
      // Graceful degradation: leave original rendered content intact.
    }
  }

  /* ── subagent completion ──────────────────────────── */

  function appendSubagentCompletion(payload: StreamEventPayload): void {
    if (!payload) return
    const parentSession =
      (payload as { parent_session_key?: string }).parent_session_key ||
      (payload as { parentSessionKey?: string }).parentSessionKey ||
      ''
    const sessionKey = deps.getSessionKey()
    if (parentSession && sessionKey && parentSession !== sessionKey) return

    const text = JSON.stringify(payload)
    const timestamp = Date.now()
    const options = {
      provenanceKind: 'internal_system',
      provenanceSourceSessionKey:
        (payload as { child_session_key?: string }).child_session_key ||
        (payload as { childSessionKey?: string }).childSessionKey ||
        '',
      provenanceSourceTool: 'subagent_completion',
    }
    deps.pushMessage({ role: 'system', text, ts: timestamp, ...options })
    deps.addMessage('system', text, timestamp, options)
  }

  return {
    buildToolCallDOM,
    buildToolResultDOM,
    appendToolCall,
    appendToolResult,
    settleToolResultCard,
    reconstructToolCalls,
    appendSubagentCompletion,
    // Exposed for the controller's `_refreshRunningSearchProviderBadges`
    //which re-badges still-running web_search cards.
    injectProviderBadge: (summary: Element | null, provider: string): void =>
      injectProviderBadge(summary, provider),
  }
}

export type ToolRenderer = ReturnType<typeof createToolRenderer>
