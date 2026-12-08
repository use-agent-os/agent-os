import sharedHljs from 'highlight.js/lib/core'
import bash from 'highlight.js/lib/languages/bash'
import c from 'highlight.js/lib/languages/c'
import cpp from 'highlight.js/lib/languages/cpp'
import csharp from 'highlight.js/lib/languages/csharp'
import css from 'highlight.js/lib/languages/css'
import diff from 'highlight.js/lib/languages/diff'
import django from 'highlight.js/lib/languages/django'
import dockerfile from 'highlight.js/lib/languages/dockerfile'
import go from 'highlight.js/lib/languages/go'
import graphql from 'highlight.js/lib/languages/graphql'
import ini from 'highlight.js/lib/languages/ini'
import java from 'highlight.js/lib/languages/java'
import javascript from 'highlight.js/lib/languages/javascript'
import json from 'highlight.js/lib/languages/json'
import kotlin from 'highlight.js/lib/languages/kotlin'
import lua from 'highlight.js/lib/languages/lua'
import makefile from 'highlight.js/lib/languages/makefile'
import markdownGrammar from 'highlight.js/lib/languages/markdown'
import php from 'highlight.js/lib/languages/php'
import python from 'highlight.js/lib/languages/python'
import r from 'highlight.js/lib/languages/r'
import ruby from 'highlight.js/lib/languages/ruby'
import rust from 'highlight.js/lib/languages/rust'
import scss from 'highlight.js/lib/languages/scss'
import sql from 'highlight.js/lib/languages/sql'
import swift from 'highlight.js/lib/languages/swift'
import typescript from 'highlight.js/lib/languages/typescript'
import xml from 'highlight.js/lib/languages/xml'
import yaml from 'highlight.js/lib/languages/yaml'
import { Marked, type Token, type Tokens } from 'marked'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  bindCopy,
  bindHighlight,
  bindStreamingHighlight,
  chatMarkdown,
  endsInsideOpenFence,
  render,
  resetStreamingHighlight,
  setStreamingHighlightCeiling,
  streamingHighlightCacheSize,
} from './markdown'
import { createStreamController } from './transcript/stream'
import * as qr from '@/lib/qr'
// The desktop bundle runs the chat's registrations first, then loads the file
// viewer's grammars onto the same core (Files, Changes): the chat guesses
// among all of them, and the order breaks ties between equal guesses.
import '@/lib/code-highlight'

/*
 * A frozen copy of the chat's highlighting on main before streaming was
 * changed, on an instance of its own so nothing the chat does now can reach
 * it: views/chat/markdown.ts registered six grammars, lib/code-highlight.ts
 * (loaded in the desktop bundle) added the rest of its list on the same core,
 * and bindHighlight ran highlightElement on every block.
 */
const mainHljs = sharedHljs.newInstance()
mainHljs.registerLanguage('bash', bash)
mainHljs.registerLanguage('javascript', javascript)
mainHljs.registerLanguage('json', json)
mainHljs.registerLanguage('python', python)
mainHljs.registerLanguage('typescript', typescript)
mainHljs.registerLanguage('yaml', yaml)
// lib/code-highlight.ts's list, in its order: a grammar added there must be
// added here too, or the "same order" test below fails.
const MAIN_FILE_VIEWER_LANGUAGES = {
  bash,
  c,
  cpp,
  csharp,
  css,
  diff,
  django,
  dockerfile,
  go,
  graphql,
  ini,
  java,
  javascript,
  json,
  kotlin,
  lua,
  makefile,
  markdown: markdownGrammar,
  php,
  python,
  r,
  ruby,
  rust,
  scss,
  sql,
  swift,
  typescript,
  xml,
  yaml,
}
for (const [name, language] of Object.entries(MAIN_FILE_VIEWER_LANGUAGES)) {
  if (!mainHljs.getLanguage(name)) mainHljs.registerLanguage(name, language)
}

it('the shared core holds the grammars main had, in the same order', () => {
  expect(sharedHljs.listLanguages()).toEqual(mainHljs.listLanguages())
})

it('loading the chat renderer after the file viewer sets up no grammar again', async () => {
  const register = vi.spyOn(sharedHljs, 'registerLanguage')
  vi.resetModules()
  await import('@/lib/code-highlight')
  await import('./markdown')
  expect(register).not.toHaveBeenCalled()
})

function mainBindHighlight(container: HTMLElement): void {
  container.querySelectorAll<HTMLElement>('pre code').forEach((code) => {
    try {
      mainHljs.highlightElement(code)
    } catch {
      // Unknown language aliases degrade to readable, unhighlighted code.
    }
  })
}

/** Copy-button ids come from a counter; everything else must match. */
function normalize(html: string): string {
  return html.replace(/chat-code-[0-9a-z]+/g, 'chat-code-N')
}

/** A finished message as main showed it (render() is the same code as main's). */
function mainFinalHtml(markdown: string): string {
  const el = document.createElement('div')
  el.innerHTML = render(markdown.trim())
  bindCopy(el)
  mainBindHighlight(el)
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

function newController() {
  const thread = document.createElement('div')
  document.body.appendChild(thread)
  const controller = createStreamController({ current: thread }, { markdown: chatMarkdown })
  return { thread, controller }
}

/** Feed `text` to the controller in `n` deltas, each in its own animation frame. */
function feed(
  controller: ReturnType<typeof createStreamController>,
  thread: HTMLElement,
  text: string,
  n: number,
  during?: (segment: HTMLElement, sent: string) => void,
): void {
  let sent = ''
  for (const delta of deltas(text, n)) {
    controller.appendDelta(delta)
    runFrames()
    sent += delta
    const segments = thread.querySelectorAll<HTMLElement>('.msg.streaming .msg-text-seg')
    const segment = segments[segments.length - 1]
    if (segment && during) during(segment, sent)
  }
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
  const { thread, controller } = newController()
  controller.startStreaming()
  feed(controller, thread, markdown, n, during)
  const bubble = controller.getStreamBubble() as HTMLElement
  controller.endStreaming()
  controller.clearViewLocalStreamState('test_cleanup')
  thread.remove()
  return bubble.querySelector<HTMLElement>('.msg-text-seg') as HTMLElement
}

beforeEach(() => {
  frames = []
  resetStreamingHighlight()
  vi.stubGlobal('requestAnimationFrame', (fn: () => void) => frames.push(fn))
  vi.stubGlobal('cancelAnimationFrame', () => {})
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

/* ── the open-fence question against marked itself ─────────────────────── */

const lexer = new Marked()

type Walkable = Token & { tokens?: Walkable[]; items?: Array<{ tokens: Walkable[] }> }

/** Fenced code tokens in document order, as marked reads `source`. */
function fences(source: string): Tokens.Code[] {
  const out: Tokens.Code[] = []
  const walk = (tokens: Walkable[]): void => {
    for (const token of tokens) {
      if (token.type === 'code' && (token as Tokens.Code).codeBlockStyle !== 'indented') {
        out.push(token as Tokens.Code)
      }
      if (token.type === 'list') for (const item of token.items ?? []) walk(item.tokens)
      else if (token.tokens) walk(token.tokens)
    }
  }
  walk(lexer.lexer(source, { ...lexer.defaults, gfm: true, breaks: true }) as Walkable[])
  return out
}

/**
 * Every way a fenced block is written inside each container, closed in
 * different ways; with each document, the prefix a further line of the
 * container starts with.
 */
function fenceCorpus(): Array<[string, string]> {
  const containers: Array<[string, string]> = [
    ['', ''],
    ['  ', '  '],
    ['   ', '   '],
    ['    ', '    '],
    ['> ', '> '],
    ['- ', '  '],
    ['1. ', '   '],
    ['> - ', '>   '],
  ]
  const openers = ['```', '````', '~~~', '~~~~']
  const bodies = (fence: string): string[][] => [
    ['a = 1'],
    ['a = 1', fence.slice(0, 2)],
    ['x', fence.startsWith('`') ? '~~~' : '```'],
    ['x', '```js'],
    ['x', `    ${fence}`],
    ['x', '', 'y'],
  ]
  const closers = (fence: string): string[] => [fence, `${fence}${fence[0]}  `, `   ${fence}`]
  const docs: Array<[string, string]> = []
  for (const [first, cont] of containers) {
    for (const fence of openers) {
      bodies(fence).forEach((body, i) => {
        for (const closer of closers(fence)) {
          for (const eol of ['\n', '\r\n']) {
            const info = i % 2 ? ' ts' : ''
            const lines = [
              `${first}${fence}${info}`,
              ...body.map((line) => (line ? `${cont}${line}` : '')),
              `${cont}${closer}`,
              '',
              'After.',
            ]
            docs.push([lines.join(eol), cont])
          }
        }
      })
    }
  }
  return docs
}

describe('endsInsideOpenFence', () => {
  it.each([
    ['no code at all', 'Just *prose*.', false],
    ['a closed block', '```ts\nconst a = 1\n```\n', false],
    ['a block still open', 'Text\n\n```ts\nconst a = 1\n', true],
    ['only the opening fence so far', 'Text\n\n```py', true],
    ['a half-written closing fence', '```ts\nconst a = 1\n``', true],
    ['a closing fence with no line break yet', '```ts\nconst a = 1\n```', true],
    ['a longer fence closed by a shorter run', '````md\n```ts\nx\n```\n', true],
    ['a longer fence closed', '````md\n```ts\nx\n```\n````\n', false],
    ['a tilde fence not closed by backticks', '~~~\nplain\n```\n', true],
    ['a fence in a list item', '1. Run:\n   ```bash\n   ls\n', true],
    ['a closed fence in a block quote', '> ```\n> x\n> ```\n', false],
    ['a block quote ended by a blank line', '> ```\n> x\n\n', false],
    ['a blank line inside a list item', '- ```\n  x\n\n', true],
    ['a closing line indented four spaces', '```\nx\n    ```\n', true],
    ['CRLF line endings, open', '```ts\r\nconst a = 1\r\n', true],
    ['CRLF line endings, closed', '```ts\r\nconst a = 1\r\n```\r\n', false],
    ['an indented code block', '    code\n', false],
    ['backticks in a backtick info string', '```js `x`\nnot a block\n', false],
  ])('%s', (_name, source, open) => {
    expect(endsInsideOpenFence(source)).toBe(open)
  })

  // marked is the judge: the last fenced block of a prefix is still open when
  // one more line inside its container changes the block's text or language.
  it('agrees with marked on every prefix of a generated corpus', () => {
    const docs = fenceCorpus()
    expect(docs.length).toBeGreaterThan(1000)
    for (const [doc, cont] of docs) {
      for (let end = 1; end <= doc.length; end += 1) {
        const prefix = doc.slice(0, end)
        const seen = fences(prefix)
        const last = seen[seen.length - 1]
        const open = endsInsideOpenFence(prefix)
        const label = JSON.stringify(prefix)
        if (!last) {
          expect(open, label).toBe(false)
          continue
        }
        const eol = prefix.endsWith('\n') ? '' : '\n'
        const next = fences(`${prefix}${eol}${cont}zzz`)[seen.length - 1]
        if (next?.text !== last.text || next?.lang !== last.lang) {
          expect(open, label).toBe(true)
        } else if (open) {
          // Only a closing fence without its line break yet may wait.
          expect(endsInsideOpenFence(`${prefix}\n`), label).toBe(false)
        }
      }
    }
  })
})

/* ── streaming ─────────────────────────────────────────────────────────── */

/** A per-test token, so blocks highlighted by an earlier test are new text here. */
function token(): string {
  return Math.random().toString(36).slice(2, 8)
}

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
  })

  it('does not guess the language of an unnamed block', () => {
    const spy = vi.spyOn(sharedHljs, 'highlightElement')
    const source = `\`\`\`\nSELECT '${token()}' FROM users;\n\`\`\`\n`
    const el = document.createElement('div')
    el.innerHTML = render(source)
    bindStreamingHighlight(el, source)
    expect(spy).not.toHaveBeenCalled()
    expect(el.querySelector('pre code')?.children).toHaveLength(0)
  })

  it('draws each QR image once per flush', () => {
    const spy = vi.spyOn(qr, 'qrDataUrl')
    const source = `![pay](agentos-qr:0x${token()})\n\n\`\`\`ts\nconst a = 1\n`
    const el = document.createElement('div')
    el.innerHTML = render(source)
    bindStreamingHighlight(el, source)
    expect(spy).toHaveBeenCalledTimes(1)
    expect(el.querySelector('img')?.getAttribute('src')).toMatch(/^data:image\/svg\+xml;base64,/)
    expect(el.querySelector<HTMLElement>('pre code')?.dataset.highlighted).toBeUndefined()
  })

  it('reuses the first highlighting of a block on later flushes', () => {
    const spy = vi.spyOn(sharedHljs, 'highlightElement')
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

describe('the streaming cache', () => {
  function flushBlock(text: string): void {
    const source = `\`\`\`ts\n${text}\n\`\`\`\n`
    const el = document.createElement('div')
    el.innerHTML = render(source)
    bindStreamingHighlight(el, source)
  }

  describe('under a small ceiling', () => {
    // The default ceiling holds megabytes; the rule is the same at 400.
    beforeEach(() => setStreamingHighlightCeiling(400))
    afterEach(() => setStreamingHighlightCeiling())

    it('stops highlighting new blocks once full, and keeps what it has', () => {
      const spy = vi.spyOn(sharedHljs, 'highlightElement')
      const texts = Array.from({ length: 20 }, (_, i) => `const n${i} = ${i}`)
      for (let frame = 0; frame < 3; frame += 1) for (const text of texts) flushBlock(text)
      const { blocks, chars } = streamingHighlightCacheSize()
      expect(blocks).toBeGreaterThan(0)
      expect(blocks).toBeLessThan(texts.length)
      // Under the ceiling plus the last block's markup.
      expect(chars).toBeLessThan(400 + 200)
      // Every block was highlighted at most once over the three frames.
      expect(spy).toHaveBeenCalledTimes(blocks)
    })

    it('leaves a block larger than the ceiling plain, in its final box', () => {
      const spy = vi.spyOn(sharedHljs, 'highlightElement')
      const source = `\`\`\`ts\n// ${'a'.repeat(500)}\n\`\`\`\n`
      const el = document.createElement('div')
      el.innerHTML = render(source)
      bindStreamingHighlight(el, source)
      const code = el.querySelector<HTMLElement>('pre code')
      expect(spy).not.toHaveBeenCalled()
      expect(code?.children).toHaveLength(0)
      expect(code?.classList.contains('hljs')).toBe(true)
      expect(streamingHighlightCacheSize()).toEqual({ blocks: 0, chars: 0 })
    })
  })

  it('keeps nothing from a block that came in already marked highlighted', () => {
    const spy = vi.spyOn(sharedHljs, 'highlightElement')
    const el = document.createElement('div')
    el.innerHTML =
      '<pre><code class="language-ts" data-highlighted="yes"><b>not</b> from hljs</code></pre>'
    bindStreamingHighlight(el, '')
    expect(spy).not.toHaveBeenCalled()
    expect(streamingHighlightCacheSize()).toEqual({ blocks: 0, chars: 0 })
  })

  it.each([
    ['ends', (c: ReturnType<typeof createStreamController>) => c.endStreaming()],
    [
      'is aborted',
      (c: ReturnType<typeof createStreamController>) => c.endStreaming({ reason: 'aborted' }),
    ],
    [
      'is dropped from the view',
      (c: ReturnType<typeof createStreamController>) => c.clearViewLocalStreamState('test'),
    ],
  ])('is emptied when the stream %s', (_name, stop) => {
    const { thread, controller } = newController()
    controller.startStreaming()
    feed(controller, thread, '```ts\nconst a = 1\n```\n\nand ```py\nx = 2\n```\n\nMore', 20)
    expect(streamingHighlightCacheSize().blocks).toBeGreaterThan(0)
    stop(controller)
    expect(streamingHighlightCacheSize()).toEqual({ blocks: 0, chars: 0 })
    controller.clearViewLocalStreamState('test_cleanup')
    thread.remove()
  })

  it('is emptied when a new stream starts', () => {
    flushBlock('const left = "over"')
    const { thread, controller } = newController()
    controller.startStreaming()
    expect(streamingHighlightCacheSize().blocks).toBe(0)
    controller.clearViewLocalStreamState('test_cleanup')
    thread.remove()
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
    const spy = vi.spyOn(sharedHljs, 'highlightElement')
    let openSeen = false
    const segment = streamReply(reply, 200, (seg, sent) => {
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
    const calls = spy.mock.calls
    // Two named blocks highlighted once each while streaming, nothing guessed;
    // the final pass then highlights the three blocks, as main does.
    const streamed = calls.slice(0, calls.length - 3)
    expect(streamed).toHaveLength(2)
    for (const [code] of streamed) expect(code.className).toMatch(/language-(bash|yaml)/)
    expect(segment.querySelectorAll('pre code[data-highlighted="yes"]')).toHaveLength(3)
  })

  it('highlights each of more than 64 finished blocks once over the whole stream', () => {
    const t = token()
    const count = 70
    const reply = Array.from({ length: count }, (_, i) => `\`\`\`ts\nn${i}${t}\n\`\`\`\n`).join('')
    const spy = vi.spyOn(sharedHljs, 'highlightElement')
    // Two blocks a frame: the last few frames re-render more than 64 finished
    // blocks, which a cache that evicts would highlight again on each of them.
    streamReply(reply, count / 2)
    const calls = spy.mock.calls
    // The final pass highlights every block once more, as main does.
    const streamed = calls.slice(0, calls.length - count)
    expect(streamed).toHaveLength(count)
    expect(new Set(streamed.map(([code]) => code.textContent)).size).toBe(count)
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

/* ── no layout jump ────────────────────────────────────────────────────── */

/** What decides a block's box: its wrapper, its `pre`, and the theme's `.hljs` class. */
function boxes(container: HTMLElement): string[] {
  return [...container.querySelectorAll<HTMLElement>('pre code')].map((code) => {
    const pre = code.parentElement as HTMLElement
    return JSON.stringify([
      pre.parentElement?.className,
      pre.className,
      pre.parentElement?.querySelector('.code-lang')?.textContent,
      code.classList.contains('hljs'),
      code.classList.contains('code-content'),
    ])
  })
}

describe('a block keeps its box from first frame to finished', () => {
  it.each([
    ['a known language', 'ts', 'const a = 1\nconst b = 2'],
    ['an alias', 'sh', 'ls -la\necho done'],
    ['text', 'text', 'plain words\nmore words'],
    ['toml', 'toml', '[tool]\nname = "x"'],
    ['console', 'console', '$ agentos status\nrunning'],
    ['nohighlight', 'nohighlight', 'left alone'],
    ['no language', '', 'SELECT 1;\nSELECT 2;'],
  ])('%s', (_name, language, body) => {
    const t = token()
    const reply = `Before ${t}.\n\n\`\`\`${language}\n${body}\n\`\`\`\n\nAfter.`
    const opening = `\`\`\`${language}\n`
    const frames: string[][] = []
    // While the opening line is still being typed its label is too (`c` on
    // the way to `console`), on main as well: compare from its line break on.
    const segment = streamReply(reply, 60, (seg, sent) => {
      if (sent.includes(opening)) frames.push(boxes(seg))
    })
    const final = boxes(segment)
    expect(final).toHaveLength(1)
    const withBlock = frames.filter((frame) => frame.length === 1)
    expect(withBlock.length).toBeGreaterThan(5)
    for (const frame of withBlock) expect(frame).toEqual(final)
  })
})

/* ── untrusted text stays text ─────────────────────────────────────────── */

const PAYLOAD =
  '<img src=x onerror="alert(1)"><script>alert(2)</script><svg onload=alert(3)></svg>' +
  '<a href="javascript:alert(4)" data-ticket-src="https://evil.example">x</a>'

function assertInert(el: HTMLElement): void {
  expect(el.querySelector('img, script, svg, a[href^="javascript"], [data-ticket-src]')).toBeNull()
  for (const node of el.querySelectorAll('*')) {
    for (const attr of node.getAttributeNames()) {
      expect(attr).not.toMatch(/^on|^data-ticket|^src$/)
    }
  }
}

describe('markup inside code stays text', () => {
  it.each(['html', 'xml', 'js', ''])('in a ```%s block, open and then cached', (language) => {
    const reply = `Look:\n\n\`\`\`${language}\n${PAYLOAD}\n${PAYLOAD}\n\`\`\`\n\nAnd again:\n\n\`\`\`${language}\n${PAYLOAD}\n\`\`\`\n\nDone ${token()}.`
    const spy = vi.spyOn(sharedHljs, 'highlightElement')
    let checked = 0
    const segment = streamReply(reply, 80, (seg) => {
      assertInert(seg)
      checked += 1
    })
    expect(checked).toBeGreaterThan(10)
    assertInert(segment)
    // The payload is in the DOM as the text of the code, not as markup.
    expect(segment.querySelector('pre code')?.textContent).toContain('<img src=x onerror=')
    if (language) {
      // Named blocks went through the cache on later frames.
      expect(spy.mock.calls.length).toBeLessThan(10)
    }
  })

  it('a cached block written back on another flush stays text', () => {
    const source = `\`\`\`html\n${PAYLOAD}\n\`\`\`\n`
    const first = document.createElement('div')
    first.innerHTML = render(source)
    bindStreamingHighlight(first, source)
    const again = document.createElement('div')
    again.innerHTML = render(source)
    const spy = vi.spyOn(sharedHljs, 'highlightElement')
    bindStreamingHighlight(again, source)
    expect(spy).not.toHaveBeenCalled()
    assertInert(again)
    expect(again.querySelector('pre code')?.textContent).toBe(`${PAYLOAD}\n`)
  })
})

/* ── finished messages look as they did on main ───────────────────────── */

const LABELLED: Array<[string, string]> = [
  ['prose with inline code', 'Run `agentos status` and check **gateway**: it says `running`.'],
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
  [
    'unknown labels',
    '```text\nplain <b>words</b>\n```\n\n```toml\n[tool]\nname = "x"\n```\n\n```console\n$ ls\n```',
  ],
  ['an unknown language', "```klingon\nqapla' <b>bold</b>\n```"],
  [
    'nested fences',
    '````md\nUse a fence:\n\n```bash\necho "inner"\n```\n````\n\nAnd a tilde one:\n\n~~~yaml\nkey: `value`\n~~~',
  ],
  [
    'a long fence',
    `\`\`\`\`\`python\n${Array.from({ length: 80 }, (_, i) => `x${i} = ${i} * 2  # \`\`\` not a fence`).join('\n')}\n\`\`\`\`\``,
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
  ['CRLF line endings', 'Run:\r\n\r\n```bash\r\nls -la\r\n```\r\n\r\nDone.'],
]

/** Unlabelled blocks, and the language main's highlighting guessed for each. */
const UNLABELLED: Array<[string, string, string]> = [
  [
    'sql',
    'sql',
    'SELECT u.id, u.name, COUNT(o.id) AS orders\nFROM users u\nLEFT JOIN orders o ON o.user_id = u.id\nWHERE u.created_at > NOW() - INTERVAL 30 DAY\nGROUP BY u.id, u.name\nORDER BY orders DESC;',
  ],
  [
    'go',
    'go',
    'package main\n\nimport "fmt"\n\nfunc main() {\n\tch := make(chan int)\n\tgo func() { ch <- 42 }()\n\tfmt.Println(<-ch)\n}',
  ],
  [
    'rust',
    'rust',
    'use std::collections::HashMap;\n\nfn main() {\n    let mut m: HashMap<&str, i32> = HashMap::new();\n    m.insert("a", 1);\n    if let Some(v) = m.get("a") {\n        println!("{}", v);\n    }\n}',
  ],
  [
    'css',
    'css',
    '.chat .msg {\n  display: flex;\n  margin: 0 auto;\n  color: #333;\n}\n\n@media (max-width: 600px) {\n  .chat { padding: 4px; }\n}',
  ],
  [
    'html',
    'django',
    '<!DOCTYPE html>\n<html>\n  <head><title>Demo</title></head>\n  <body>\n    <div class="app" id="root"></div>\n    <script src="main.js"></script>\n  </body>\n</html>',
  ],
  [
    'diff',
    'diff',
    'diff --git a/src/app.ts b/src/app.ts\nindex 1a2b3c4..5d6e7f8 100644\n--- a/src/app.ts\n+++ b/src/app.ts\n@@ -1,4 +1,4 @@\n-const port = 3000\n+const port = 8080\n export default port',
  ],
  [
    'shell',
    'bash',
    '$ agentos jobs list --json\n#!/usr/bin/env bash\nset -euo pipefail\nfor f in *.log; do\n  echo "$f"\ndone',
  ],
  [
    'json',
    'json',
    '{\n  "ok": true,\n  "count": 3,\n  "items": [{"id": "daily", "enabled": true}]\n}',
  ],
  [
    'prose-like text',
    'kotlin',
    'The gateway restarted at noon.\nNothing else changed; the logs are clean.',
  ],
  ['python', 'python', 'def f(x):\n    return [i * 2 for i in range(x)]\n\nprint(f(3))'],
  ['yaml', 'yaml', 'name: agentos\nversion: 2\nitems:\n  - a\n  - b'],
]

describe('a finished message looks as it did on main', () => {
  it.each(LABELLED)('%s', (_name, markdown) => {
    expect(normalize(streamReply(markdown, 40).innerHTML)).toBe(mainFinalHtml(markdown))
  })

  it.each(UNLABELLED)('an unlabelled %s block', (_name, guessed, body) => {
    const markdown = `Output:\n\n\`\`\`\n${body}\n\`\`\`\n\nThat is it.`
    const streamed = streamReply(markdown, 40)
    expect(normalize(streamed.innerHTML)).toBe(mainFinalHtml(markdown))
    // Main's guess, written down: a smaller set of languages would change it.
    const code = streamed.querySelector('pre code') as HTMLElement
    expect(code.className).toContain(`language-${guessed}`)
  })

  it('history rendering (bindHighlight) gives the same HTML as main', () => {
    const all = [
      ...LABELLED.map(([, md]) => md),
      ...UNLABELLED.map(([, , body]) => `\`\`\`\n${body}\n\`\`\``),
    ]
    for (const markdown of all) {
      const el = document.createElement('div')
      el.innerHTML = render(markdown.trim())
      bindCopy(el)
      bindHighlight(el)
      expect(normalize(el.innerHTML)).toBe(mainFinalHtml(markdown))
    }
  })
})

/* ── every way a stream ends ───────────────────────────────────────────── */

const SPLIT_REPLY = [
  'First:\n\n```ts\nconst a = 1\n```\n\nThen an unnamed one:\n\n```\nSELECT 1;\n```\n\nNow writing ```py\n',
  '```python\nfor i in range(3):\n    print(i)\n```\n\nAnd ```text\nplain\n```\n\nNearly ',
  'done:\n\n```go\npackage main\nfunc main() {}\n```\n\nThe end.',
]

/** Each text segment in the thread is what main showed for its Markdown. */
function expectSegmentsAsMain(thread: HTMLElement, sources: string[]): void {
  const segments = [...thread.querySelectorAll<HTMLElement>('.msg-text-seg')]
  expect(segments).toHaveLength(sources.length)
  segments.forEach((segment, i) => {
    expect(normalize(segment.innerHTML)).toBe(mainFinalHtml(sources[i] ?? ''))
    for (const code of segment.querySelectorAll<HTMLElement>('pre code')) {
      if (!/language-text/.test(code.className)) expect(code.dataset.highlighted).toBe('yes')
    }
  })
}

describe('every block is highlighted when the stream ends', () => {
  it('after an abort in the middle of an open block', () => {
    const { thread, controller } = newController()
    controller.startStreaming()
    const sent = `${SPLIT_REPLY[0]}${SPLIT_REPLY[1]}`.slice(0, -40)
    feed(controller, thread, sent, 50)
    controller.endStreaming({ reason: 'aborted' })
    expectSegmentsAsMain(thread, [sent])
    controller.clearViewLocalStreamState('test_cleanup')
    thread.remove()
  })

  it('after a steer splits the reply', () => {
    const { thread, controller } = newController()
    controller.startStreaming()
    feed(controller, thread, SPLIT_REPLY[0] ?? '', 30)
    controller.splitStreamAtSteer('')
    expect(streamingHighlightCacheSize().blocks).toBe(0)
    feed(controller, thread, `${SPLIT_REPLY[1]}${SPLIT_REPLY[2]}`, 30)
    controller.endStreaming()
    expectSegmentsAsMain(thread, [SPLIT_REPLY[0] ?? '', `${SPLIT_REPLY[1]}${SPLIT_REPLY[2]}`])
    controller.clearViewLocalStreamState('test_cleanup')
    thread.remove()
  })

  it('when tool calls split the reply into segments', () => {
    const { thread, controller } = newController()
    controller.startStreaming()
    SPLIT_REPLY.forEach((part, i) => {
      feed(controller, thread, part, 25)
      if (i < SPLIT_REPLY.length - 1) {
        controller.appendToolCall({ name: 'read_file', tool_use_id: `t${i}`, input: {} })
      }
    })
    controller.endStreaming()
    expectSegmentsAsMain(thread, SPLIT_REPLY)
    controller.clearViewLocalStreamState('test_cleanup')
    thread.remove()
  })
})
