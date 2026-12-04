import { readFileSync } from 'node:fs'
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest'
import { stripAssistantText } from '../logic'
import {
  createToolRenderer,
  toolDisplayName,
  toolIconName,
  fmtToolDuration,
  toolResultIsError,
  toolResultIsTruncated,
  parseSubagentCompletion,
  isControlPlaneToolName,
  type ToolRowActions,
} from './tools'

const toolSource = readFileSync('src/views/chat/transcript/tools.ts', 'utf8')

function createToolHarness(
  searchProvider = '',
  extra: Partial<Parameters<typeof createToolRenderer>[0]> = {},
) {
  const bubble = document.createElement('div')
  const body = document.createElement('div')
  body.className = 'msg-body'
  bubble.appendChild(body)

  const renderer = createToolRenderer({
    ensureStreamBubble: () => bubble,
    markVisibleStreamEvent: () => {},
    flushPendingTextSegment: () => {},
    newTextSegment: () => document.createElement('div'),
    scrollToBottom: () => {},
    getAutoScroll: () => false,
    pushSegment: () => {},
    getSearchProvider: () => searchProvider,
    setSearchProvider: () => {},
    getSessionKey: () => 'agent:main:webchat:test',
    addMessage: () => null,
    pushMessage: () => {},
    ...extra,
  })

  return { body, renderer }
}

// Pure-helper parity tests. Every asserted string/format is confirmed against
// the legacy source (static/js/views/chat.js) at the cited line, NOT guessed.

describe('toolDisplayName', () => {
  it('returns the raw name for a non-publish tool', () => {
    expect(toolDisplayName('bash', '')).toBe('bash')
  })

  it('falls back to "tool" for an empty name', () => {
    expect(toolDisplayName('', '')).toBe('tool')
  })

  it('appends the basename target for publish_artifact (object input)', () => {
    // → `${name} - ${basename(name||path)}`
    expect(toolDisplayName('publish_artifact', { path: '/tmp/out/report.md' })).toBe(
      'publish_artifact - report.md',
    )
  })

  it('parses a JSON-string input for publish_artifact and prefers name over path', () => {
    expect(toolDisplayName('publish_artifact', '{"name":"final.html","path":"/x/y.html"}')).toBe(
      'publish_artifact - final.html',
    )
  })

  it('returns the bare name for publish_artifact when no target resolves', () => {
    expect(toolDisplayName('publish_artifact', '')).toBe('publish_artifact')
  })
})

describe('toolIconName', () => {
  it('maps tool families to a consistent vector icon and uses zap as the fallback', () => {
    expect(toolIconName('exec_command')).toBe('terminal')
    expect(toolIconName('write_file')).toBe('pen-line')
    expect(toolIconName('web_search')).toBe('search')
    expect(toolIconName('http_request')).toBe('globe')
    expect(toolIconName('memory_store')).toBe('brain-circuit')
    expect(toolIconName('unknown_tool')).toBe('zap')
  })

  it('does not keep platform-dependent emoji glyphs in the tool renderer', () => {
    expect(toolSource).not.toMatch(/\p{Extended_Pictographic}/u)
  })
})

describe('fmtToolDuration', () => {
  it('returns "" for falsy or negative input', () => {
    expect(fmtToolDuration(0)).toBe('')
    expect(fmtToolDuration(-5)).toBe('')
  })

  it('renders sub-10s durations to one decimal second', () => {
    // s < 10 → `${s.toFixed(1)}s`
    expect(fmtToolDuration(450)).toBe('0.5s')
    expect(fmtToolDuration(1500)).toBe('1.5s')
  })

  it('rounds 10s..60s to whole seconds', () => {
    // s < 60 → `${Math.round(s)}s`
    expect(fmtToolDuration(12000)).toBe('12s')
    expect(fmtToolDuration(59400)).toBe('59s')
  })

  it('renders >=60s as `${m}m${s}s`', () => {
    // `${Math.floor(s/60)}m${Math.round(s%60)}s`
    expect(fmtToolDuration(75000)).toBe('1m15s')
    expect(fmtToolDuration(125000)).toBe('2m5s')
  })
})

describe('toolResultIsError', () => {
  it('is true when execution_status.status is error/timeout/cancelled', () => {
    expect(toolResultIsError({ execution_status: { status: 'error' } })).toBe(true)
    expect(toolResultIsError({ execution_status: { status: 'timeout' } })).toBe(true)
    expect(toolResultIsError({ execution_status: { status: 'cancelled' } })).toBe(true)
  })

  it('is false when execution_status.status is a success-ish string', () => {
    // A present status string short-circuits the is_error fallback.
    expect(toolResultIsError({ execution_status: { status: 'success' } })).toBe(false)
    expect(toolResultIsError({ execution_status: { status: 'success' }, is_error: true })).toBe(
      false,
    )
  })

  it('falls back to is_error/isError/error flags when no status object', () => {
    expect(toolResultIsError({ is_error: true })).toBe(true)
    expect(toolResultIsError({ isError: true })).toBe(true)
    expect(toolResultIsError({ error: 'boom' })).toBe(true)
    expect(toolResultIsError({})).toBe(false)
  })
})

describe('toolResultIsTruncated', () => {
  it('is true only when execution_status.truncated is truthy', () => {
    expect(toolResultIsTruncated({ execution_status: { truncated: true } })).toBe(true)
    expect(toolResultIsTruncated({ execution_status: { truncated: false } })).toBe(false)
    expect(toolResultIsTruncated({ truncated: true })).toBe(false)
    expect(toolResultIsTruncated({})).toBe(false)
  })
})

describe('parseSubagentCompletion', () => {
  it('parses a subagent_completion JSON payload', () => {
    const text = JSON.stringify({ type: 'subagent_completion', child_session_key: 'a:b' })
    expect(parseSubagentCompletion(text)).toEqual({
      type: 'subagent_completion',
      child_session_key: 'a:b',
    })
  })

  it('returns null for JSON of a different type', () => {
    expect(parseSubagentCompletion('{"type":"other"}')).toBeNull()
  })

  it('returns null for non-JSON text', () => {
    expect(parseSubagentCompletion('not json')).toBeNull()
  })
})

describe('isControlPlaneToolName', () => {
  it('is true only for router_control', () => {
    expect(isControlPlaneToolName('router_control')).toBe(true)
    expect(isControlPlaneToolName('bash')).toBe(false)
    expect(isControlPlaneToolName('')).toBe(false)
  })
})

describe('tool activity DOM states', () => {
  it('renders a compact running row with an accessible status and blocks expansion', () => {
    const { body, renderer } = createToolHarness()
    renderer.appendToolCall({
      name: 'skill_view',
      tool_use_id: 'tool-running',
      input: { skill: 'bankr' },
    })

    const details = body.querySelector<HTMLDetailsElement>('.chat-tools-collapse')!
    const summary = details.querySelector<HTMLElement>('.chat-tools-summary')!
    const status = summary.querySelector<HTMLElement>('.chat-tools-status')!
    const icon = summary.querySelector<HTMLElement>('.chat-tools-icon')!
    const name = summary.querySelector<HTMLElement>('.chat-tools-name')!

    expect(details).toHaveClass('chat-tools-collapse--running')
    expect(details).toHaveAttribute('data-tool-name', 'skill_view')
    expect(summary).toHaveAttribute('aria-disabled', 'true')
    expect(status).toHaveAttribute('data-status', 'running')
    expect(status).toHaveAttribute('aria-label', 'Running')
    expect(icon).toHaveAttribute('data-icon', 'file-text')
    expect(icon).toHaveAttribute('aria-hidden', 'true')
    expect(icon).toBeEmptyDOMElement()
    expect(name).toHaveTextContent('skill_view')
    expect(details.querySelector('.chat-tool-input')).toHaveTextContent('"skill": "bankr"')

    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    expect(summary.dispatchEvent(click)).toBe(false)
    expect(details.open).toBe(false)
  })

  it('settles a successful row with elapsed time, result content, and expansion enabled', () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(1_000)
      const { body, renderer } = createToolHarness()
      renderer.appendToolCall({
        name: 'exec_command',
        tool_use_id: 'tool-success',
        input: { cmd: 'bankr status' },
      })

      vi.setSystemTime(2_500)
      renderer.appendToolResult({
        name: 'exec_command',
        tool_use_id: 'tool-success',
        result: 'authenticated',
        execution_status: { status: 'success' },
      })

      const details = body.querySelector<HTMLDetailsElement>('[data-tool-id="tool-success"]')!
      const summary = details.querySelector<HTMLElement>('.chat-tools-summary')!
      const status = summary.querySelector<HTMLElement>('.chat-tools-status')!

      expect(details).not.toHaveClass('chat-tools-collapse--running')
      expect(details).toHaveClass('chat-tools-collapse--success')
      expect(summary).not.toHaveAttribute('aria-disabled')
      expect(status).toHaveAttribute('data-status', 'success')
      expect(status).toHaveAttribute('aria-label', 'Completed in 1.5s')
      expect(status).toHaveTextContent('1.5s')
      expect(details.querySelector('.chat-tool-result-preview')).toHaveTextContent('authenticated')
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps a search provider between the tool name and status controls', () => {
    const { body, renderer } = createToolHarness('brave')
    renderer.appendToolCall({
      name: 'web_search',
      tool_use_id: 'tool-search',
      input: { query: 'AgentOS' },
    })

    const summary = body.querySelector<HTMLElement>('.chat-tools-summary')!
    const children = Array.from(summary.children)
    const provider = summary.querySelector<HTMLElement>('.chat-tool-provider')!
    const name = summary.querySelector<HTMLElement>('.chat-tools-name')!
    const status = summary.querySelector<HTMLElement>('.chat-tools-status')!

    expect(provider).toHaveTextContent('brave')
    expect(children.indexOf(name)).toBeLessThan(children.indexOf(provider))
    expect(children.indexOf(provider)).toBeLessThan(children.indexOf(status))
  })

  it('settles a failed row with an accessible failure state', () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(5_000)
      const { body, renderer } = createToolHarness()
      renderer.appendToolCall({
        name: 'exec_command',
        tool_use_id: 'tool-error',
        input: { cmd: 'exit 1' },
      })

      vi.setSystemTime(5_500)
      renderer.appendToolResult({
        name: 'exec_command',
        tool_use_id: 'tool-error',
        result: 'permission denied',
        execution_status: { status: 'error' },
      })

      const details = body.querySelector<HTMLDetailsElement>('[data-tool-id="tool-error"]')!
      const status = details.querySelector<HTMLElement>('.chat-tools-status')!

      expect(details).toHaveClass('chat-tools-collapse--error')
      expect(status).toHaveAttribute('data-status', 'error')
      expect(status).toHaveAttribute('aria-label', 'Failed in 0.5s')
      expect(details.querySelector('.chat-tool-result')).toHaveClass('chat-tool-result--error')
      expect(details.querySelector('.chat-tool-result-preview')).toHaveTextContent(
        'permission denied',
      )
    } finally {
      vi.useRealTimers()
    }
  })
})

// Plan mode was removed; sessions recorded before that still hold
// exit_plan_mode calls. They read as any other tool row: no approval card.
describe('a legacy exit_plan_mode call', () => {
  const RESULT = JSON.stringify({ status: 'plan_presented', plan: '1. Read\n2. Write' })

  it('settles as a plain tool row on the live stream', () => {
    const { body, renderer } = createToolHarness()
    renderer.appendToolCall({ name: 'exit_plan_mode', tool_use_id: 'p1', input: {} })
    renderer.appendToolResult({ name: 'exit_plan_mode', tool_use_id: 'p1', result: RESULT })
    expect(body.querySelector('[data-tool-id="p1"]')).not.toBeNull()
    expect(body.querySelector('.chat-plan-card, .chat-ask-card')).toBeNull()
    expect(body.querySelector('button')).toBeNull()
  })

  it('rebuilds as a plain tool row from history', () => {
    const { body, renderer } = createToolHarness()
    renderer.reconstructToolCalls(
      body.parentElement!,
      [
        { type: 'tool_use', tool_use_id: 'p1', name: 'exit_plan_mode', input: {} },
        { type: 'tool_result', tool_use_id: 'p1', name: 'exit_plan_mode', content: RESULT },
      ],
      { stripText: stripAssistantText, renderText: () => {} },
    )
    expect(body.querySelector('[data-tool-id="p1"]')).not.toBeNull()
    expect(body.querySelector('.chat-plan-card, .chat-ask-card')).toBeNull()
    expect(body.querySelector('button')).toBeNull()
  })
})

describe('reconstructToolCalls text segments', () => {
  const MARKER =
    '[generated artifact omitted: ranges-boar-base-20260927T105305Z.json (application/vnd.agentos.lp+json)]'

  it('strips the generated-artifact marker from a text segment between tool calls', () => {
    const { body, renderer } = createToolHarness()
    const bubble = body.parentElement!
    renderer.reconstructToolCalls(
      bubble,
      [
        { type: 'text', text: 'Reading the pool.' },
        {
          type: 'tool_use',
          tool_use_id: 'lp-1',
          name: 'exec_command',
          input: { command: 'agentos trade lp ranges boar --chain base --json' },
        },
        { type: 'tool_result', tool_use_id: 'lp-1', content: '{"version": 1}' },
        { type: 'text', text: `Here is the distribution.\n\n${MARKER}` },
        { type: 'text', text: MARKER },
      ],
      {
        stripText: stripAssistantText,
        renderText: (text, into) => {
          into.textContent = text
        },
      },
    )
    const segments = [...body.querySelectorAll('.msg-text-seg')].map((n) => n.textContent)
    expect(segments).toEqual(['Reading the pool.', 'Here is the distribution.'])
    expect(body.textContent).not.toContain('generated artifact omitted')
  })

  it('is wired to the same strip the whole-message path uses', () => {
    // The history renderer's segment strip once skipped the artifact marker
    // while the whole-message path did not; both now share one helper.
    const transcript = readFileSync('src/views/chat/useTranscript.ts', 'utf8')
    expect(transcript).toMatch(/stripText: stripAssistantText,/)
  })
})

describe('tool-row actions', () => {
  // Rows stamp their start time: a fixed clock lets two renders compare byte for byte.
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(10_000)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  function withActions(
    actions: ToolRowActions | null = null,
    extra: Partial<Parameters<typeof createToolRenderer>[0]> = {},
  ) {
    const openWorkspacePath = vi.fn()
    const openBrowser = vi.fn()
    const workspaceWrite = vi.fn()
    const current: { actions: ToolRowActions | null } = {
      actions: actions ?? { openWorkspacePath, openBrowser },
    }
    const harness = createToolHarness('', {
      toolRowActions: () => current.actions,
      workspaceWrite,
      ...extra,
    })
    return { ...harness, openWorkspacePath, openBrowser, workspaceWrite, current }
  }

  function runLive(
    renderer: ReturnType<typeof createToolHarness>['renderer'],
    name: string,
    input: unknown,
    result: Record<string, unknown> = { result: 'ok' },
  ) {
    renderer.appendToolCall({ name, tool_use_id: `id-${name}`, input })
    renderer.appendToolResult({ name, tool_use_id: `id-${name}`, ...result })
  }

  const buttons = (root: Element) =>
    Array.from(
      root.querySelectorAll<HTMLButtonElement>(
        '.chat-tool-actions > .chat-tool-actions__list > .chat-tool-open',
      ),
    )
  const row = (root: Element, id: string) => root.querySelector(`[data-tool-id="${id}"]`)!
  /** The action line of a row: its next sibling, outside the <details>. */
  const lineOf = (details: Element) => {
    const next = details.nextElementSibling
    return next?.classList.contains('chat-tool-actions') ? next : null
  }

  it('leaves the DOM exactly as it was when no console hands actions over', () => {
    const plain = createToolHarness()
    const none = createToolHarness('', { toolRowActions: () => null })
    const empty = withActions({})
    for (const { renderer } of [plain, none, empty]) {
      runLive(renderer, 'write_file', { path: 'notes/a.md', content: 'x' })
      runLive(renderer, 'browser', { action: 'open', url: 'https://example.com' })
    }
    expect(plain.body.querySelector('.chat-tool-actions')).toBeNull()
    expect(none.body.innerHTML).toBe(plain.body.innerHTML)
    expect(empty.body.innerHTML).toBe(plain.body.innerHTML)
  })

  it('leaves history rows exactly as they were when no console hands actions over', () => {
    const segments = [
      { type: 'tool_use', tool_use_id: 'h1', name: 'write_file', input: { path: 'todo.md' } },
      { type: 'tool_result', tool_use_id: 'h1', content: 'written' },
      { type: 'tool_use', tool_use_id: 'h2', name: 'browser', input: { action: 'open' } },
      { type: 'tool_result', tool_use_id: 'h2', content: 'ok' },
    ]
    const render = { stripText: (text: string) => text, renderText: () => {} }
    const plain = createToolHarness()
    const none = createToolHarness('', { toolRowActions: () => null })
    plain.renderer.reconstructToolCalls(plain.body.parentElement!, segments, render)
    none.renderer.reconstructToolCalls(none.body.parentElement!, segments, render)
    expect(plain.body.querySelector('.chat-tool-actions')).toBeNull()
    expect(none.body.innerHTML).toBe(plain.body.innerHTML)
  })

  it('adds nothing to a tool that names no path', () => {
    const { body, renderer } = withActions()
    const plain = createToolHarness()
    runLive(renderer, 'exec_command', { cmd: 'ls', path: 'x' })
    runLive(plain.renderer, 'exec_command', { cmd: 'ls', path: 'x' })
    expect(body.innerHTML).toBe(plain.body.innerHTML)
  })

  it('puts Open in Files on one line right under a finished live row, outside it', () => {
    const { body, renderer, openWorkspacePath } = withActions()
    renderer.appendToolCall({
      name: 'write_file',
      tool_use_id: 'w1',
      input: { path: 'report/q3.md', content: '# Q3' },
    })
    // Running: no action yet.
    expect(body.querySelector('.chat-tool-actions')).toBeNull()
    renderer.appendToolResult({ name: 'write_file', tool_use_id: 'w1', result: 'written' })

    const details = row(body, 'w1')
    // The row's body ends with its result; the line is the row's next sibling,
    // so it shows while the row is closed.
    expect(details.querySelector('.chat-tools-body')!.lastElementChild).toHaveClass(
      'chat-tool-result',
    )
    expect(details.querySelector('.chat-tool-actions')).toBeNull()
    const line = lineOf(details)!
    expect(line).not.toBeNull()
    expect(details).not.toHaveAttribute('open')
    expect(line).toHaveAttribute('role', 'group')
    expect(line).toHaveAttribute('aria-label', 'Open in Files')
    expect(line.getAttribute('data-tool-id')).toBeNull()
    const label = line.querySelector('.chat-tool-actions__label')!
    expect(label).toHaveTextContent('Open in Files')
    expect(label).toHaveAttribute('aria-hidden', 'true')
    expect(label.nextElementSibling).toHaveClass('chat-tool-actions__list')

    const [button] = buttons(body)
    expect(buttons(body)).toHaveLength(1)
    expect(button).toHaveAttribute('type', 'button')
    expect(button).toHaveTextContent('q3.md')
    expect(button!.firstElementChild!.tagName).toBe('SPAN')
    expect(button).toHaveAttribute('title', 'report/q3.md')
    expect(button).toHaveAttribute('aria-label', 'Open report/q3.md in Files')
    expect(button).toHaveAttribute('data-path', 'report/q3.md')
    expect(button).not.toHaveAttribute('data-kind')
    button!.click()
    expect(openWorkspacePath).toHaveBeenCalledWith('report/q3.md', button)
  })

  it('offers no file to open on a row whose tool failed, live or from history', () => {
    const { body, renderer } = withActions()
    runLive(renderer, 'list_dir', { path: 'no/such/dir' }, { result: 'not found', is_error: true })
    expect(lineOf(row(body, 'id-list_dir'))).toBeNull()
    // A browser row keeps Open in Browser, whatever its result.
    runLive(renderer, 'browser', { action: 'open', url: 'https://x.test' }, { is_error: true })
    expect(buttons(body).map((b) => b.textContent)).toEqual(['Open in Browser'])

    const history = withActions()
    const segments = [
      { type: 'tool_use', tool_use_id: 'h1', name: 'read_file', input: { path: 'gone.md' } },
      { type: 'tool_result', tool_use_id: 'h1', content: 'no such file', is_error: true },
      { type: 'tool_use', tool_use_id: 'h2', name: 'read_file', input: { path: 'here.md' } },
      { type: 'tool_result', tool_use_id: 'h2', content: 'ok' },
    ]
    const render = { stripText: (text: string) => text, renderText: () => {} }
    history.renderer.reconstructToolCalls(history.body.parentElement!, segments, render)
    expect(buttons(history.body).map((b) => b.dataset.path)).toEqual(['here.md'])
  })

  it('offers at most five paths, each named by its file', () => {
    const { body, renderer, openWorkspacePath } = withActions()
    const files = ['a.py', 'b.py', 'c.py', 'd.py', 'e.py', 'f.py', 'g.py'].map((f) => `src/${f}`)
    const patch = ['*** Begin Patch', ...files.map((f) => `*** Update File: ${f}`), '*** End Patch']
    runLive(renderer, 'apply_patch', { patch: patch.join('\n') })
    const shown = buttons(body)
    expect(shown.map((b) => b.dataset.path)).toEqual(files.slice(0, 5))
    expect(shown[0]).toHaveTextContent('a.py')
    expect(shown[0]).toHaveAttribute('aria-label', 'Open src/a.py in Files')
    // One label for the whole line, not one per chip.
    expect(body.querySelectorAll('.chat-tool-actions__label')).toHaveLength(1)
    shown[3]!.click()
    expect(openWorkspacePath).toHaveBeenCalledWith('src/d.py', shown[3])
  })

  it('names a chip by its path in the workspace, and opens the path as typed', () => {
    const { body, renderer, openWorkspacePath } = withActions()
    const typed = '/home/node/.agentos/workspace/research/l2-fee-brief.md'
    runLive(renderer, 'read_file', { path: typed })
    const [chip] = buttons(body)
    expect(chip).toHaveTextContent('l2-fee-brief.md')
    expect(chip).toHaveAttribute('title', 'research/l2-fee-brief.md')
    expect(chip).toHaveAttribute('aria-label', 'Open research/l2-fee-brief.md in Files')
    expect(chip).toHaveAttribute('data-path', typed)
    chip!.click()
    expect(openWorkspacePath).toHaveBeenCalledWith(typed, chip)
    // Outside any workspace: named as typed.
    runLive(renderer, 'list_dir', { path: '/etc' })
    expect(buttons(body)[1]).toHaveAttribute('aria-label', 'Open /etc in Files')
  })

  it('marks a folder chip as a folder', () => {
    const { body, renderer } = withActions()
    runLive(renderer, 'list_dir', { path: 'report' })
    expect(buttons(body)[0]).toHaveAttribute('data-kind', 'directory')
  })

  it('reads the path from the call when the result does not repeat it, and from a JSON input', () => {
    const { body, renderer } = withActions()
    renderer.appendToolCall({
      name: 'read_file',
      tool_use_id: 'r1',
      input: '{"path": "docs/x.md"}',
    })
    renderer.appendToolResult({ tool_use_id: 'r1', result: 'text' })
    expect(buttons(body).map((b) => b.dataset.path)).toEqual(['docs/x.md'])
  })

  it('puts the actions on a row whose result is empty, but not on a failed row', () => {
    const { body, renderer } = withActions()
    runLive(renderer, 'list_dir', { path: 'src' }, { result: '' })
    runLive(
      renderer,
      'edit_file',
      { path: 'src/a.py' },
      { result: 'no match', execution_status: { status: 'error' } },
    )
    expect(buttons(body).map((b) => b.dataset.path)).toEqual(['src'])
    expect(lineOf(row(body, 'id-list_dir'))).not.toBeNull()
    expect(lineOf(row(body, 'id-edit_file'))).toBeNull()
  })

  it('adds the actions once when a result is replayed', () => {
    const { body, renderer } = withActions()
    runLive(renderer, 'read_file', { path: 'a.md' })
    renderer.appendToolResult({ name: 'read_file', tool_use_id: 'id-read_file', result: 'ok' })
    expect(body.querySelectorAll('.chat-tool-actions')).toHaveLength(1)
  })

  it('keeps each line under its own row while later rows and text arrive', () => {
    const { body, renderer } = withActions()
    renderer.appendToolCall({ name: 'read_file', tool_use_id: 'a', input: { path: 'a.md' } })
    renderer.appendToolCall({ name: 'read_file', tool_use_id: 'b', input: { path: 'b.md' } })
    renderer.appendToolResult({ name: 'read_file', tool_use_id: 'b', result: 'ok' })
    renderer.appendToolResult({ name: 'read_file', tool_use_id: 'a', result: 'ok' })
    expect(lineOf(row(body, 'a'))!.querySelector('.chat-tool-open')).toHaveAttribute(
      'data-path',
      'a.md',
    )
    expect(lineOf(row(body, 'b'))!.querySelector('.chat-tool-open')).toHaveAttribute(
      'data-path',
      'b.md',
    )
  })

  it('puts Open in Browser on a finished browser row only, as one chip without a label', () => {
    const { body, renderer, openBrowser } = withActions()
    renderer.appendToolCall({ name: 'browser', tool_use_id: 'b1', input: { action: 'snapshot' } })
    expect(body.querySelector('.chat-tool-open')).toBeNull()
    renderer.appendToolResult({ name: 'browser', tool_use_id: 'b1', result: 'page' })
    const line = lineOf(row(body, 'b1'))!
    expect(line.querySelector('.chat-tool-actions__label')).toBeNull()
    expect(line).not.toHaveAttribute('role')
    const [button] = buttons(body)
    expect(button).toHaveTextContent('Open in Browser')
    expect(button).toHaveAttribute('data-kind', 'browser')
    expect(button).toHaveAttribute('data-tool-action', 'open-browser')
    button!.click()
    expect(openBrowser).toHaveBeenCalledWith(button)
  })

  describe('Open in Browser, once per message', () => {
    const browserChips = (root: Element) =>
      Array.from(root.querySelectorAll('.chat-tool-open[data-tool-action="open-browser"]'))
    const call = (
      renderer: ReturnType<typeof createToolHarness>['renderer'],
      name: string,
      id: string,
      input: unknown = { action: 'open' },
    ) => renderer.appendToolCall({ name, tool_use_id: id, input })
    const finish = (
      renderer: ReturnType<typeof createToolHarness>['renderer'],
      name: string,
      id: string,
    ) => renderer.appendToolResult({ name, tool_use_id: id, result: 'ok' })

    it('sits on the latest finished browser row, moving as later ones finish', () => {
      const { body, renderer, openBrowser } = withActions()
      for (const id of ['b1', 'b2', 'b3', 'b4']) {
        call(renderer, 'browser', id)
        finish(renderer, 'browser', id)
        expect(browserChips(body)).toHaveLength(1)
        expect(
          lineOf(row(body, id))!.querySelector('[data-tool-action="open-browser"]'),
        ).not.toBeNull()
      }
      // The rows it left carry no empty line.
      for (const id of ['b1', 'b2', 'b3']) expect(lineOf(row(body, id))).toBeNull()
      const [chip] = browserChips(body)
      ;(chip as HTMLButtonElement).click()
      expect(openBrowser).toHaveBeenCalledWith(chip)
    })

    it('stays on a later row when an earlier one finishes after it', () => {
      const { body, renderer } = withActions()
      call(renderer, 'browser', 'b1')
      call(renderer, 'browser', 'b2')
      finish(renderer, 'browser', 'b2')
      finish(renderer, 'browser', 'b1')
      expect(browserChips(body)).toHaveLength(1)
      expect(lineOf(row(body, 'b1'))).toBeNull()
      expect(lineOf(row(body, 'b2'))).not.toBeNull()
    })

    it('leaves file chips alone, and gives each message its own', () => {
      const first = withActions()
      call(first.renderer, 'browser', 'b1')
      finish(first.renderer, 'browser', 'b1')
      call(first.renderer, 'read_file', 'r1', { path: 'a.md' })
      finish(first.renderer, 'read_file', 'r1')
      call(first.renderer, 'browser', 'b2')
      finish(first.renderer, 'browser', 'b2')
      expect(buttons(first.body).map((b) => b.dataset.toolAction)).toEqual([
        'open-file',
        'open-browser',
      ])
      expect(lineOf(row(first.body, 'r1'))!.querySelectorAll('.chat-tool-open')).toHaveLength(1)
      // Another message (another bubble) keeps its own chip.
      const second = withActions()
      call(second.renderer, 'browser', 'b9')
      finish(second.renderer, 'browser', 'b9')
      expect(browserChips(first.body)).toHaveLength(1)
      expect(browserChips(second.body)).toHaveLength(1)
    })

    it('is one chip, on the last browser row, in a message rebuilt from history', () => {
      const { body, renderer } = withActions()
      const segments = ['h1', 'h2', 'h3', 'h4'].flatMap((id) => [
        { type: 'tool_use', tool_use_id: id, name: 'browser', input: { action: 'open' } },
        { type: 'tool_result', tool_use_id: id, content: 'ok' },
      ])
      renderer.reconstructToolCalls(body.parentElement!, segments, {
        stripText: (text) => text,
        renderText: () => {},
      })
      expect(browserChips(body)).toHaveLength(1)
      expect(lineOf(row(body, 'h4'))).not.toBeNull()
      expect(body.querySelectorAll('.chat-tool-actions')).toHaveLength(1)
    })

    it('keeps its one chip when another row in the message becomes a card', () => {
      const card = () => {
        const el = document.createElement('div')
        el.className = 'acp-run'
        return el
      }
      const { body, renderer } = withActions(null, { harnessCard: card })
      call(renderer, 'browser', 'b1')
      finish(renderer, 'browser', 'b1')
      call(renderer, 'sessions_spawn', 's1', { runtime: 'acp', task: 'fix it' })
      renderer.appendToolResult({
        name: 'sessions_spawn',
        tool_use_id: 's1',
        input: { runtime: 'acp', task: 'fix it' },
        result: JSON.stringify({ runtime: 'acp', session_key: 'agent:main:acp:c1' }),
      })
      expect(body.querySelector('.acp-run')).not.toBeNull()
      call(renderer, 'browser', 'b2')
      finish(renderer, 'browser', 'b2')
      expect(browserChips(body)).toHaveLength(1)
      expect(lineOf(row(body, 'b2'))).not.toBeNull()
    })

    it('touches nothing without actions handed over', () => {
      const plain = createToolHarness()
      const none = createToolHarness('', { toolRowActions: () => null })
      for (const { renderer } of [plain, none]) {
        for (const id of ['b1', 'b2']) {
          call(renderer, 'browser', id)
          finish(renderer, 'browser', id)
        }
      }
      expect(none.body.innerHTML).toBe(plain.body.innerHTML)
      expect(plain.body.querySelector('.chat-tool-actions')).toBeNull()
    })
  })

  it('offers only the actions the console handed over, and reads them live', () => {
    const only = withActions({ openBrowser: vi.fn() })
    runLive(only.renderer, 'write_file', { path: 'a.md' })
    expect(only.body.querySelector('.chat-tool-actions')).toBeNull()

    const live = withActions()
    runLive(live.renderer, 'read_file', { path: 'a.md' })
    const next = vi.fn()
    live.current.actions = { openWorkspacePath: next }
    buttons(live.body)[0]!.click()
    expect(next).toHaveBeenCalledWith('a.md', buttons(live.body)[0])
    expect(live.openWorkspacePath).not.toHaveBeenCalled()
  })

  it('carries the same actions on history rows', () => {
    const { body, renderer, openWorkspacePath } = withActions()
    renderer.reconstructToolCalls(
      body.parentElement!,
      [
        {
          type: 'tool_use',
          tool_use_id: 'h1',
          name: 'write_file',
          input: { path: 'todo.md', content: '- a' },
        },
        { type: 'tool_use', tool_use_id: 'h2', name: 'browser', input: { action: 'open' } },
        { type: 'tool_use', tool_use_id: 'h3', name: 'read_file', input: { path: 'never.md' } },
        { type: 'tool_result', tool_use_id: 'h1', content: 'written' },
        { type: 'tool_result', tool_use_id: 'h2', content: 'ok' },
      ],
      { stripText: (text) => text, renderText: () => {} },
    )
    expect(buttons(lineOf(row(body, 'h1'))!).map((b) => b.dataset.path)).toEqual(['todo.md'])
    expect(row(body, 'h1').querySelector('.chat-tool-actions')).toBeNull()
    expect(buttons(lineOf(row(body, 'h2'))!).map((b) => b.dataset.toolAction)).toEqual([
      'open-browser',
    ])
    // A call that never got its result is not finished: no action.
    expect(lineOf(row(body, 'h3'))).toBeNull()
    expect(body.querySelectorAll('.chat-tool-actions')).toHaveLength(2)
    const [chip] = buttons(lineOf(row(body, 'h1'))!)
    chip!.click()
    expect(openWorkspacePath).toHaveBeenCalledWith('todo.md', chip)
  })

  // A row that becomes a harness run card takes its line along: a line left
  // behind would sit under the wrong neighbour.
  it('leaves no line behind when a card takes a row’s place', () => {
    const card = () => {
      const el = document.createElement('div')
      el.className = 'acp-run'
      return el
    }
    const spawn = {
      name: 'sessions_spawn',
      input: { runtime: 'acp', task: 'fix it' },
      result: JSON.stringify({ runtime: 'acp', session_key: 'agent:main:acp:c1' }),
    }

    const live = withActions(null, { harnessCard: card })
    live.renderer.appendToolCall({ name: 'read_file', tool_use_id: 's1', input: { path: 'a.md' } })
    live.renderer.appendToolResult({ name: 'read_file', tool_use_id: 's1', result: 'ok' })
    expect(live.body.querySelectorAll('.chat-tool-actions')).toHaveLength(1)
    live.renderer.appendToolResult({ ...spawn, tool_use_id: 's1' })
    expect(live.body.querySelector('.acp-run')).not.toBeNull()
    expect(live.body.querySelector('.chat-tool-actions')).toBeNull()

    const history = withActions(null, { harnessCard: card })
    history.renderer.reconstructToolCalls(
      history.body.parentElement!,
      [
        { type: 'tool_use', tool_use_id: 'h1', name: 'read_file', input: { path: 'a.md' } },
        { type: 'tool_result', tool_use_id: 'h1', content: 'ok' },
        {
          type: 'tool_result',
          tool_use_id: 'h1',
          name: 'sessions_spawn',
          input: spawn.input,
          content: spawn.result,
        },
      ],
      { stripText: (text) => text, renderText: () => {} },
    )
    expect(history.body.querySelector('.acp-run')).not.toBeNull()
    expect(history.body.querySelector('.chat-tool-actions')).toBeNull()
  })

  it('signals a live result of a file-changing tool, never history or a read', () => {
    const { body, renderer, workspaceWrite } = withActions()
    runLive(renderer, 'read_file', { path: 'a.md' })
    expect(workspaceWrite).not.toHaveBeenCalled()
    runLive(renderer, 'write_file', { path: 'a.md' })
    runLive(renderer, 'exec_command', { cmd: 'touch b' }, { result: '' })
    expect(workspaceWrite).toHaveBeenCalledTimes(2)
    renderer.reconstructToolCalls(
      body.parentElement!,
      [
        { type: 'tool_use', tool_use_id: 'h1', name: 'write_file', input: { path: 'x.md' } },
        { type: 'tool_result', tool_use_id: 'h1', content: 'written' },
      ],
      { stripText: (text) => text, renderText: () => {} },
    )
    expect(workspaceWrite).toHaveBeenCalledTimes(2)
  })
})

describe('tool-row actions wiring', () => {
  it('reaches the renderer from useTranscript through live refs', () => {
    const transcript = readFileSync('src/views/chat/useTranscript.ts', 'utf8')
    expect(transcript).toMatch(/onOpenWorkspacePathRef\.current = opts\.onOpenWorkspacePath/)
    expect(transcript).toMatch(/toolRowActions: \(\) =>/)
    expect(transcript).toMatch(/workspaceWrite: \(\) => onWorkspaceWriteRef\.current\?\.\(\)/)
    const stream = readFileSync('src/views/chat/transcript/stream.ts', 'utf8')
    expect(stream).toMatch(/toolRowActions: deps\.toolRowActions,/)
    expect(stream).toMatch(/workspaceWrite: deps\.workspaceWrite,/)
  })
})
