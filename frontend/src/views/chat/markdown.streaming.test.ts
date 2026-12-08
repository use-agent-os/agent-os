import sharedHljs from 'highlight.js/lib/core'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
// The desktop bundle loads the file viewer's grammars onto the shared core
// (Files, Changes): the configuration the chat highlighted with until now.
import '@/lib/code-highlight'
import { HIGHLIGHT_GRAMMARS } from '@/lib/highlight-grammars'
import {
  bindCopy,
  bindHighlight,
  bindStreamingHighlight,
  chatHighlighter,
  chatMarkdown,
  endsInsideOpenFence,
  render,
} from './markdown'
import { createStreamController } from './transcript/stream'

const CHAT_SIX = ['bash', 'javascript', 'json', 'python', 'typescript', 'yaml']

/** The chat's highlighting before this change, verbatim, on the shared core. */
function previousBindHighlight(container: HTMLElement): void {
  container.querySelectorAll<HTMLElement>('pre code').forEach((code) => {
    try {
      sharedHljs.highlightElement(code)
    } catch {
      // Unknown language aliases degrade to readable, unhighlighted code.
    }
  })
}

/** Copy-button ids come from a counter; everything else must match. */
function normalize(html: string): string {
  return html.replace(/chat-code-[0-9a-z]+/g, 'chat-code-N')
}

function previousFinalHtml(markdown: string, guessAmong?: string[]): string {
  const el = document.createElement('div')
  el.innerHTML = render(markdown.trim())
  bindCopy(el)
  if (guessAmong) sharedHljs.configure({ languages: guessAmong })
  try {
    previousBindHighlight(el)
  } finally {
    sharedHljs.configure({ languages: undefined })
  }
  return normalize(el.innerHTML)
}

/** Split into `n` deltas of near-equal length. */
function deltas(text: string, n: number): string[] {
  const size = Math.max(1, Math.ceil(text.length / n))
  const out: string[] = []
  for (let i = 0; i < text.length; i += size) out.push(text.slice(i, i + size))
  return out
}

let frames: Array<() => void> = []

function runFrames(): void {
  const pending = frames
  frames = []
  for (const frame of pending) frame()
}

/**
 * Stream `markdown` through the real controller with the chat renderer, every
 * delta in its own animation frame (the worst case), then end the turn.
 */
function streamReply(
  markdown: string,
  n: number,
  during?: (segment: HTMLElement, sent: string) => void,
): HTMLElement {
  const thread = document.createElement('div')
  document.body.appendChild(thread)
  const controller = createStreamController({ current: thread }, { markdown: chatMarkdown })
  controller.startStreaming()
  let sent = ''
  for (const delta of deltas(markdown, n)) {
    controller.appendDelta(delta)
    runFrames()
    sent += delta
    const segment = thread.querySelector<HTMLElement>('.msg-text-seg')
    if (segment && during) during(segment, sent)
  }
  const bubble = controller.getStreamBubble() as HTMLElement
  controller.endStreaming()
  controller.clearViewLocalStreamState('test_cleanup')
  thread.remove()
  return bubble.querySelector<HTMLElement>('.msg-text-seg') as HTMLElement
}

beforeEach(() => {
  frames = []
  vi.stubGlobal('requestAnimationFrame', (fn: () => void) => frames.push(fn))
  vi.stubGlobal('cancelAnimationFrame', () => {})
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

/** A per-test token, so blocks highlighted by an earlier test are new text here. */
function token(): string {
  return Math.random().toString(36).slice(2, 8)
}

describe('endsInsideOpenFence', () => {
  it.each([
    ['no code at all', 'Just *prose*.', false],
    ['a closed block', '```ts\nconst a = 1\n```\n', false],
    ['a closed block at the very end', '```ts\nconst a = 1\n```', false],
    ['a block still open', 'Text\n\n```ts\nconst a = 1\n', true],
    ['only the opening fence so far', 'Text\n\n```py', true],
    ['a half-written closing fence', '```ts\nconst a = 1\n``', true],
    ['a longer fence closed by a shorter run', '````md\n```ts\nx\n```\n', true],
    ['a longer fence closed', '````md\n```ts\nx\n```\n````\n', false],
    ['a tilde fence', '~~~\nplain\n', true],
    ['a tilde fence not closed by backticks', '~~~\nplain\n```\n', true],
    ['a fence in a list item', '1. Run:\n   ```bash\n   ls\n', true],
    ['a closed fence in a block quote', '> ```\n> x\n> ```\n', false],
    ['backticks in a backtick info string', '```js `x`\nnot a block\n', false],
    ['a closing fence with an info string', '```\nx\n```js\n', true],
  ])('%s', (_name, source, open) => {
    expect(endsInsideOpenFence(source)).toBe(open)
  })
})

describe('chat highlighter instance', () => {
  it('is not the shared core the file viewer registers on', () => {
    expect(chatHighlighter).not.toBe(sharedHljs)
    for (const name of Object.keys(HIGHLIGHT_GRAMMARS)) {
      expect(chatHighlighter.getLanguage(name), name).toBeDefined()
    }
  })

  it('guesses an unnamed block among the six chat languages only', () => {
    const sql = 'SELECT id, name FROM users WHERE created_at > NOW() ORDER BY name;'
    expect(sharedHljs.highlightAuto(sql).language).toBe('sql')
    expect(CHAT_SIX).toContain(chatHighlighter.highlightAuto(sql).language ?? 'bash')
  })
})

describe('bindStreamingHighlight', () => {
  it('highlights a closed, named block and leaves the open one plain', () => {
    const t = token()
    const source = `\`\`\`ts\nconst done = '${t}'\n\`\`\`\n\nNext:\n\n\`\`\`python\nprint('${t}')\n`
    const el = document.createElement('div')
    el.innerHTML = render(source)
    bindStreamingHighlight(el, source)
    const [closed, open] = el.querySelectorAll<HTMLElement>('pre code')
    expect(closed?.querySelector('span[class^="hljs-"]')).not.toBeNull()
    expect(closed?.dataset.highlighted).toBe('yes')
    expect(open?.children).toHaveLength(0)
    expect(open?.textContent).toBe(`print('${t}')\n`)
    expect(open?.dataset.highlighted).toBeUndefined()
    // Same box as a highlighted block, so it does not move when it closes.
    expect(open?.classList.contains('hljs')).toBe(true)
  })

  it('does not guess the language of an unnamed block', () => {
    const spy = vi.spyOn(chatHighlighter, 'highlightElement')
    const source = `\`\`\`\nSELECT '${token()}' FROM users;\n\`\`\`\n`
    const el = document.createElement('div')
    el.innerHTML = render(source)
    bindStreamingHighlight(el, source)
    expect(spy).not.toHaveBeenCalled()
    expect(el.querySelector('pre code')?.children).toHaveLength(0)
  })

  it('reuses the first highlighting of a block on later flushes', () => {
    const spy = vi.spyOn(chatHighlighter, 'highlightElement')
    const source = `\`\`\`json\n{ "id": "${token()}" }\n\`\`\`\n`
    const first = document.createElement('div')
    first.innerHTML = render(source)
    bindStreamingHighlight(first, source)
    const again = document.createElement('div')
    again.innerHTML = render(source)
    bindStreamingHighlight(again, source)
    expect(spy).toHaveBeenCalledTimes(1)
    expect(normalize(again.innerHTML)).toBe(normalize(first.innerHTML))
  })
})

describe('streaming a reply', () => {
  it('calls the highlighter once per named block while streaming, then once per block at the end', () => {
    const t = token()
    // k = 3 blocks: two named, one unnamed.
    const reply = [
      'Setup:',
      '',
      '```bash',
      `npm install agentos-${t}`,
      'npm run build',
      '```',
      '',
      'Then the config:',
      '',
      '```yaml',
      `name: ${t}`,
      'jobs:',
      '  - id: daily',
      '```',
      '',
      'And the output:',
      '',
      '```',
      `done ${t} in 3.2s`,
      '```',
      '',
      'That is all.',
    ].join('\n')
    const spy = vi.spyOn(chatHighlighter, 'highlightElement')
    const n = 200
    let openSeen = false
    const segment = streamReply(reply, n, (seg, sent) => {
      // An open block is plain escaped code on every frame.
      if (endsInsideOpenFence(sent)) {
        openSeen = true
        const blocks = seg.querySelectorAll<HTMLElement>('pre code')
        const last = blocks[blocks.length - 1]
        expect(last?.dataset.highlighted).toBeUndefined()
        expect(last?.querySelector('span')).toBeNull()
      }
    })
    expect(openSeen).toBe(true)
    const final = spy.mock.calls.length
    // Two named blocks highlighted once each while streaming, nothing guessed;
    // the final pass then highlights the three blocks, as it did before.
    const streamed = spy.mock.calls.slice(0, final - 3)
    expect(streamed).toHaveLength(2)
    for (const [code] of streamed) expect(code.className).toMatch(/language-(bash|yaml)/)
    expect(final).toBeLessThanOrEqual(3 + 3)
    expect(segment.querySelectorAll('pre code[data-highlighted="yes"]')).toHaveLength(3)
  })

  it('streams through bindHighlight when a renderer has no streaming variant', () => {
    const bindHighlightSpy = vi.fn()
    const thread = document.createElement('div')
    document.body.appendChild(thread)
    const controller = createStreamController(
      { current: thread },
      { markdown: { render, bindCopy: () => {}, bindHighlight: bindHighlightSpy } },
    )
    controller.startStreaming()
    controller.appendDelta('```ts\nconst a = 1')
    expect(bindHighlightSpy).toHaveBeenCalledTimes(1)
    controller.endStreaming()
    controller.clearViewLocalStreamState('test_cleanup')
    thread.remove()
  })
})

// The final HTML of a streamed reply against what the chat rendered before
// this change, sample by sample.
const NAMED_AND_PLAIN: Array<[string, string]> = [
  [
    'prose with inline code',
    'Run `agentos status` and check **gateway**: it should say `running`.',
  ],
  [
    'a named block',
    'Here:\n\n```ts\nexport function add(a: number, b: number): number {\n  return a + b\n}\n```\n\nDone.',
  ],
  [
    'several named blocks and aliases',
    '```py\nimport os\nprint(os.getcwd())\n```\n\n```sh\nls -la | grep "\\.ts$"\n```\n\n```json\n{"a": [1, 2, {"b": null}]}\n```',
  ],
  [
    'languages only the file viewer registered',
    '```rust\nfn main() { println!("hi"); }\n```\n\n```go\npackage main\nfunc main() {}\n```\n\n```html\n<div class="x">&amp;</div>\n```\n\n```diff\n- old\n+ new\n```\n\n```sql\nSELECT 1;\n```',
  ],
  ['an unknown language', "```klingon\nqapla' <b>bold</b>\n```"],
  [
    'nested fences',
    '````md\nUse a fence:\n\n```bash\necho "inner"\n```\n````\n\nAnd a tilde one:\n\n~~~yaml\nkey: `value`\n~~~',
  ],
  ['a block still open at the end of the stream', 'Start:\n\n```ts\nconst unfinished = {\n  a: 1,'],
  [
    'a table',
    '| Job | Schedule | `cmd` |\n|---|---|---|\n| daily | 09:00 | `agentos run` |\n| watch | */5 | `x < y` |',
  ],
  [
    'a block in a list and a quote',
    '1. Install:\n   ```bash\n   pip install agentos\n   ```\n2. Run it.\n\n> ```python\n> print("quoted")\n> ```',
  ],
  [
    'math and dollars around code',
    'Cost is $5 and $x^2$ but not in `$HOME` or\n\n```bash\necho $PATH\n```',
  ],
  [
    'html the model wrote',
    '<pre><code class="language-python">print("raw")</code></pre>\n\n<details><summary>more</summary>text</details>',
  ],
]

const UNNAMED: Array<[string, string]> = [
  [
    'an unnamed shell transcript',
    '```\n$ agentos jobs list --json\n[{"id": "daily", "enabled": true}]\n```',
  ],
  ['an unnamed python snippet', '```\ndef f(x):\n    return [i * 2 for i in range(x)]\n```'],
  ['an unnamed yaml snippet', '```\nname: agentos\nversion: 2\nitems:\n  - a\n  - b\n```'],
  ['an unnamed json document', '```\n{"ok": true, "count": 3}\n```'],
  ['indented code', 'Text\n\n    plain indented code\n    second line\n\nMore.'],
]

describe('final HTML of a streamed reply', () => {
  it.each(NAMED_AND_PLAIN)('%s: same as before', (_name, markdown) => {
    const segment = streamReply(markdown, 40)
    expect(normalize(segment.innerHTML)).toBe(previousFinalHtml(markdown))
  })

  it.each(UNNAMED)('%s: same as before, guessed among the chat languages', (_name, markdown) => {
    const segment = streamReply(markdown, 40)
    expect(normalize(segment.innerHTML)).toBe(previousFinalHtml(markdown, CHAT_SIX))
  })

  it('history rendering (bindHighlight) matches the streamed final HTML', () => {
    for (const [, markdown] of [...NAMED_AND_PLAIN, ...UNNAMED]) {
      const el = document.createElement('div')
      el.innerHTML = render(markdown.trim())
      bindCopy(el)
      bindHighlight(el)
      expect(normalize(streamReply(markdown, 10).innerHTML)).toBe(normalize(el.innerHTML))
    }
  })
})
