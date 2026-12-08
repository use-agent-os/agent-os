import { t } from '@/i18n'
import '@/i18n/en/chat'

import DOMPurify from 'dompurify'
import hljs from 'highlight.js/lib/core'
import bash from 'highlight.js/lib/languages/bash'
import javascript from 'highlight.js/lib/languages/javascript'
import json from 'highlight.js/lib/languages/json'
import python from 'highlight.js/lib/languages/python'
import typescript from 'highlight.js/lib/languages/typescript'
import yaml from 'highlight.js/lib/languages/yaml'
import 'highlight.js/styles/github-dark.css'
import { Marked, type Token, type Tokens } from 'marked'
import { toast } from 'sonner'
import type { MarkdownDep } from './transcript/stream'
import { codeCopyText } from '@/lib/code-copy'
import { qrDataUrl } from '@/lib/qr'

// Import the lightweight core plus the languages used in AgentOS transcripts.
// Importing `highlight.js` registers every bundled grammar and adds roughly a
// megabyte to the first Chat route download. lib/code-highlight.ts registers
// the same grammars on this core for the file viewer: whichever module loads
// second leaves the ones already there alone, so none is set up twice.
for (const [name, language] of Object.entries({
  bash,
  javascript,
  json,
  python,
  typescript,
  yaml,
})) {
  if (!hljs.getLanguage(name)) hljs.registerLanguage(name, language)
}

// Ported. Code spans win at the same position,
// so dollar signs inside code are never interpreted as LaTeX-ish content.
const MATH_SCAN =
  /(```[\s\S]*?```|`[^`\n]+?`|\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([^)\n]+?\\\)|\$(?![\s\d])(?:\\\$|[^$\n])+?(?<![\s])\$)/g
const MATH_SENTINEL = /M(\d+)/g

let codeBlockId = 0

function escapeHtml(text: string): string {
  return String(text ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function nextCodeBlockId(): string {
  codeBlockId += 1
  return `chat-code-${codeBlockId.toString(36)}`
}

function stashMath(text: string): { text: string; stash: string[] } {
  const stash: string[] = []
  const stashedText = text.replace(MATH_SCAN, (match) => {
    if (match.startsWith('```') || (match.startsWith('`') && !match.startsWith('$'))) {
      return match
    }
    const index = stash.length
    stash.push(match)
    return `M${index}`
  })
  return { text: stashedText, stash }
}

function restoreMath(html: string, stash: string[]): string {
  if (stash.length === 0) return html
  return html.replace(MATH_SENTINEL, (_match, rawIndex: string) => {
    const raw = stash[Number(rawIndex)]
    if (raw === undefined) return ''
    return `<code class="math-raw" title="${escapeHtml(t('chat.mathTitle'))}">${escapeHtml(raw)}</code>`
  })
}

function wrapCodeBlocks(html: string): string {
  return html.replace(
    /<pre><code(?: class="language-([\w-]+)")?>([\s\S]*?)<\/code><\/pre>/g,
    (_match, rawLanguage: string | undefined, code: string) => {
      const id = nextCodeBlockId()
      const language = rawLanguage || ''
      const languageClass = language ? ` language-${language}` : ''
      return (
        '<div class="code-block">' +
        '<div class="code-block-header">' +
        `<span class="code-lang">${language}</span>` +
        `<button type="button" class="copy-btn" data-target="${id}" aria-label="${escapeHtml(t('chat.copyCode'))}">` +
        '<span aria-hidden="true">⧉</span> Copy</button>' +
        '</div>' +
        `<pre id="${id}"><code class="code-content${languageClass}">${code}</code></pre>` +
        '</div>'
      )
    },
  )
}

function markInlineCode(html: string): string {
  // Fenced blocks have a `code-content` class after wrapCodeBlocks, so the only
  // remaining bare code tags are inline spans emitted by marked.
  return html.replace(/<code>([\s\S]*?)<\/code>/g, '<code class="inline-code">$1</code>')
}

// Ported. Every user-controlled byte is escaped
// before the small formatting pass, so this remains safe if parsing fails.
function fallbackRender(text: string): string {
  let html = escapeHtml(text)
  html = html.replace(/```([\w-]*)\n([\s\S]*?)```/g, (_match, language: string, code: string) => {
    const id = nextCodeBlockId()
    const languageClass = language ? ` language-${language}` : ''
    return (
      '<div class="code-block">' +
      '<div class="code-block-header">' +
      `<span class="code-lang">${language}</span>` +
      `<button type="button" class="copy-btn" data-target="${id}" aria-label="${escapeHtml(t('chat.copyCode'))}">` +
      '<span aria-hidden="true">⧉</span> Copy</button>' +
      '</div>' +
      `<pre id="${id}"><code class="code-content${languageClass}">${code}</code></pre>` +
      '</div>'
    )
  })
  html = html.replace(/`([^`]+)`/g, '<code class="inline-code">$1</code>')
  html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
  html = html.replace(/\*(.+?)\*/g, '<em>$1</em>')
  html = html.replace(/^### (.+)$/gm, '<h3>$1</h3>')
  html = html.replace(/^## (.+)$/gm, '<h2>$1</h2>')
  html = html.replace(/^# (.+)$/gm, '<h1>$1</h1>')
  html = html.replace(/^- (.+)$/gm, '<li>$1</li>')
  html = html.replace(/(<li>.*<\/li>\n?)+/g, '<ul>$&</ul>')
  return html.replace(/\n\n/g, '<br><br>')
}

/**
 * `![Receive](agentos-qr:0x89E0…)` — a QR the assistant wants shown, drawn in
 * this process and inlined as a `data:` image.
 *
 * This exists because the alternative is what an assistant reaches for on its
 * own: a public QR web service, with the address in the query string. That
 * hands a third party the very thing being displayed, and it does not even
 * work — the desktop window's CSP allows no arbitrary remote image host, so it
 * renders as a broken icon. The scheme is the sanctioned way to ask, and it is
 * substituted BEFORE parsing because the sanitizer would strip an unknown URL
 * scheme off the `<img>` long before any later pass could see it.
 */
const QR_IMAGE = /!\[([^\]\n]*)\]\(\s*agentos-qr:([^)\s]+)\s*\)/g
/** Roughly a version-25 symbol. Past this a QR is unreadable on a screen. */
const QR_MAX_CHARS = 512

// The last text with QR images and what it became: a streaming flush renders
// the reply and then lexes the same text (endsInsideOpenFence), and the second
// pass takes the first one's images instead of encoding each of them again.
let lastQrText = ''
let lastQrResult = ''

function inlineQrImages(text: string): string {
  if (!text.includes('agentos-qr:')) return text
  if (text === lastQrText) return lastQrResult
  lastQrResult = encodeQrImages(text)
  lastQrText = text
  return lastQrResult
}

function encodeQrImages(text: string): string {
  return text.replace(QR_IMAGE, (whole, alt: string, payload: string) => {
    let data = payload
    try {
      data = decodeURIComponent(payload)
    } catch {
      // A stray `%` is not an encoding; take the bytes as written.
    }
    if (!data || data.length > QR_MAX_CHARS) return whole
    try {
      return `![${alt}](${qrDataUrl(data)})`
    } catch {
      // An payload the encoder refuses stays as written rather than vanishing.
      return whole
    }
  })
}

/**
 * Replace a remote image with a link to it.
 *
 * An `<img src="https://…">` in assistant markdown is a request the browser
 * makes without asking: whoever hosts it learns that this conversation reached
 * that URL, and anything the model put in the path or query — a wallet
 * address, say — goes with it. The desktop CSP blocks the load anyway and
 * leaves a broken icon, which reads as a bug rather than as a refusal. A link
 * keeps the image reachable on a deliberate click and says who would serve it.
 *
 * `data:` and `blob:` images are untouched: they are already in hand, and they
 * are how the transcript shows attachments and locally drawn QRs.
 */
function linkRemoteImages(html: string): string {
  const template = document.createElement('template')
  template.innerHTML = html
  for (const image of template.content.querySelectorAll('img[src]')) {
    const src = image.getAttribute('src') || ''
    if (!/^https?:/i.test(src)) continue
    let host = src
    try {
      host = new URL(src).host
    } catch {
      // Not parseable: show the raw src rather than claiming a host.
    }
    const note = template.ownerDocument.createElement('span')
    note.className = 'msg-extimg'
    note.title = t('chat.externalImageTitle')
    note.append(`${t('chat.externalImageBlocked')} `)
    const link = template.ownerDocument.createElement('a')
    link.setAttribute('href', src)
    link.setAttribute('target', '_blank')
    link.setAttribute('rel', 'noreferrer noopener')
    link.textContent = image.getAttribute('alt') || host
    note.appendChild(link)
    image.replaceWith(note)
  }
  return template.innerHTML
}

/**
 * Send external links to a new tab.
 *
 * The transcript is a long-lived surface: following a link in place unmounts
 * the chat and loses the scroll position and any in-flight turn. Assistant
 * markdown is untrusted, so this runs before the final sanitize pass and
 * touches only http(s) hrefs — in-page anchors and app-relative paths keep
 * their default behaviour.
 */
function openExternalLinksInNewTab(html: string): string {
  const template = document.createElement('template')
  template.innerHTML = html
  for (const anchor of template.content.querySelectorAll('a[href]')) {
    if (!/^https?:/i.test(anchor.getAttribute('href') || '')) {
      // Anything the model wrote itself is not trusted to pick a browsing
      // context — only the branch below gets to set one.
      anchor.removeAttribute('target')
      continue
    }
    anchor.setAttribute('target', '_blank')
    // noopener also blunts reverse-tabnabbing from a link the model wrote.
    anchor.setAttribute('rel', 'noreferrer noopener')
  }
  return template.innerHTML
}

// Raw HTML passes through the sanitizer, which drops tags it does not know.
// A tool call the model wrote as text (<invoke>, <tool_call>, ...) reaches the
// console only when it never ran, so its tags must stay readable instead of
// vanishing: render them as literal text. Code spans and fences never produce
// html tokens, so they are untouched.
const TEXT_TOOL_CALL_TAG_RE =
  /<\/?\s*(?:invoke|parameter|tool_calls?|tvoe_calls|function|minimax:tool_call)(?![\w-])/i

const markdown = new Marked({
  renderer: {
    html({ text }) {
      if (!TEXT_TOOL_CALL_TAG_RE.test(text)) return text
      return escapeHtml(text).replace(/\n/g, '<br>')
    },
  },
})

/** Render untrusted assistant Markdown to sanitized terminal-chat HTML. */
export function render(text: string): string {
  if (!text) return ''

  try {
    const { text: stashed, stash } = stashMath(inlineQrImages(text))
    const parsed = markdown.parse(stashed, { breaks: true, gfm: true, async: false })
    let html = String(DOMPurify.sanitize(parsed, { ALLOW_DATA_ATTR: false }))
    html = wrapCodeBlocks(html)
    html = markInlineCode(html)
    html = restoreMath(html, stash)
    html = linkRemoteImages(html)
    html = openExternalLinksInNewTab(html)
    // The transforms above add only controlled markup, but sanitize the final
    // result as the last operation so every innerHTML call receives clean HTML.
    // `target` is allowed through because the pass above is what sets it, and
    // strips any the model tried to choose for itself.
    //
    // No `data-*` attribute survives either pass except the copy buttons'
    // `data-target`, which wrapCodeBlocks adds after the first one stripped
    // the model's own. The transcript treats `data-*` as its control hooks
    // (`data-ticket-src`, `data-artifact-download`, …): model-written ones
    // would let a reply point them, and the gateway token, at any URL.
    return String(
      DOMPurify.sanitize(html, { ADD_ATTR: ['target', 'data-target'], ALLOW_DATA_ATTR: false }),
    )
  } catch {
    return fallbackRender(text)
  }
}

function focusWithoutScroll(element: HTMLElement): void {
  try {
    element.focus({ preventScroll: true })
  } catch {
    element.focus()
  }
}

function copyTextFallback(text: string): Promise<void> {
  return new Promise((resolve, reject) => {
    if (!document.body || typeof document.execCommand !== 'function') {
      reject(new Error('Clipboard API unavailable'))
      return
    }

    const textarea = document.createElement('textarea')
    const activeElement = document.activeElement as HTMLElement | null
    textarea.value = text
    textarea.setAttribute('readonly', '')
    Object.assign(textarea.style, {
      position: 'fixed',
      top: '0',
      left: '0',
      width: '1px',
      height: '1px',
      opacity: '0',
      pointerEvents: 'none',
    })

    document.body.appendChild(textarea)
    focusWithoutScroll(textarea)
    textarea.select()
    textarea.setSelectionRange(0, textarea.value.length)

    let copied = false
    try {
      copied = document.execCommand('copy')
    } catch (error) {
      reject(error)
      return
    } finally {
      textarea.remove()
      if (activeElement && typeof activeElement.focus === 'function') {
        focusWithoutScroll(activeElement)
      }
    }

    if (copied) resolve()
    else reject(new Error('Copy command rejected'))
  })
}

function copyText(text: string): Promise<void> {
  if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
    return navigator.clipboard.writeText(text).catch(() => copyTextFallback(text))
  }
  return copyTextFallback(text)
}

function showCopyStatus(button: HTMLButtonElement, label: string, duration = 1500): void {
  if (!button.dataset.copyOriginalHtml) button.dataset.copyOriginalHtml = button.innerHTML
  const previousTimer = Number(button.dataset.copyStatusTimer || 0)
  if (previousTimer) window.clearTimeout(previousTimer)

  button.textContent = label
  const timer = window.setTimeout(() => {
    button.innerHTML = button.dataset.copyOriginalHtml || '⧉ Copy'
    delete button.dataset.copyOriginalHtml
    delete button.dataset.copyStatusTimer
  }, duration)
  button.dataset.copyStatusTimer = String(timer)
}

/** Bind copy controls generated by render. */
export function bindCopy(container: HTMLElement): void {
  container.querySelectorAll<HTMLButtonElement>('.copy-btn').forEach((button) => {
    if (button.dataset.copyBound === 'true') return
    button.dataset.copyBound = 'true'
    button.addEventListener('click', () => {
      const targetId = button.dataset.target
      const target = targetId ? document.getElementById(targetId) : null
      if (!target) return

      // Wrapped prose in a plain block copies as flowing paragraphs.
      const language = button.closest('.code-block')?.querySelector('.code-lang')?.textContent ?? ''
      button.disabled = true
      void copyText(codeCopyText(target.textContent || '', language))
        .then(() => showCopyStatus(button, '✓ Copied'))
        .catch(() => {
          showCopyStatus(button, '! Failed', 1800)
          toast.error(t('chat.copyFailed'))
        })
        .finally(() => {
          button.disabled = false
        })
    })
  })
}

/** Apply syntax highlighting after the sanitized HTML has entered the DOM. */
export function bindHighlight(container: HTMLElement): void {
  container.querySelectorAll<HTMLElement>('pre code').forEach((code) => {
    try {
      hljs.highlightElement(code)
    } catch {
      // Unknown language aliases degrade to readable, unhighlighted code.
    }
  })
}

/* ── highlighting while a reply streams in ─────────────────────────────── */

/** The block-level tokens marked gives the fenced-code question below. */
type BlockToken = Token & { tokens?: BlockToken[]; items?: Array<{ tokens: BlockToken[] }> }

/** The fenced code block `tokens` end in, inside any quotes and list items. */
function trailingFence(tokens: BlockToken[]): Tokens.Code | null {
  let last: BlockToken | undefined
  let blankAfter = false
  for (let i = tokens.length - 1; i >= 0 && !last; i -= 1) {
    if (tokens[i]?.type !== 'space') last = tokens[i]
    else blankAfter = true
  }
  if (!last) return null
  if (last.type === 'code') {
    const code = last as Tokens.Code
    return code.codeBlockStyle === 'indented' ? null : code
  }
  // A blank line ends a block quote, and any fence in it (a list item goes on).
  if (last.type === 'blockquote') return blankAfter ? null : trailingFence(last.tokens ?? [])
  if (last.type === 'list') return trailingFence(last.items?.at(-1)?.tokens ?? [])
  return null
}

const FENCE_OPENING = /^ {0,3}(`{3,}|~{3,})/

/**
 * Whether `source` ends inside a fenced code block still being written: its
 * closing fence has not arrived, or has no line break after it yet (`` ``` ``
 * followed by `js` would make it a line of the block instead).
 *
 * The block structure is marked's own: `source` is lexed exactly as render()
 * parses it, so indentation, block quotes, list items, CRLF, tildes and longer
 * fences are read the way the rendered HTML reads them. All that is added is
 * which branch of marked's fence rule matched: a fence token's raw text ends
 * in its closing line, or runs to the end of the text.
 */
export function endsInsideOpenFence(source: string): boolean {
  let fence: Tokens.Code | null
  try {
    const { text } = stashMath(inlineQrImages(source))
    fence = trailingFence(
      markdown.lexer(text, { ...markdown.defaults, breaks: true, gfm: true }) as BlockToken[],
    )
  } catch {
    // render() fell back to its own formatting: keep the last block plain.
    return true
  }
  if (!fence) return false
  // A top-level token's raw text keeps the line break after it.
  const lines = fence.raw.replace(/\n$/, '').split('\n')
  const run = FENCE_OPENING.exec(lines[0] ?? '')?.[1] ?? ''
  const last = lines.length > 1 ? (lines[lines.length - 1] ?? '') : ''
  // marked's closing line: ` {0,3}` + the opening run + `[~`]*` + spaces.
  const closed = !!run && last.trimStart().startsWith(run) && /^ {0,3}[`~]+ *$/.test(last)
  if (!closed) return true
  const text = source.replace(/\r\n?/g, '\n')
  return !text.endsWith('\n') && text.endsWith(last.trimStart())
}

// highlight.js's defaults: the `languageDetectRe` naming a block's language,
// and the class that opts a block out.
const LANGUAGE_CLASS = /\blang(?:uage)?-([\w-]+)\b/i
const NO_HIGHLIGHT = /^(no-?highlight)$/i

/**
 * The language highlight.js will read off `code` (its `blockLanguage`): a
 * grammar name, `no-highlight` (a name it does not know, or the opt-out
 * class), or undefined when it will guess.
 */
function blockLanguage(code: HTMLElement): string | undefined {
  const classes = `${code.className} ${(code.parentNode as Element | null)?.className ?? ''}`
  const named = LANGUAGE_CLASS.exec(classes)
  if (named) return hljs.getLanguage(named[1] ?? '') ? named[1] : 'no-highlight'
  return classes.split(/\s+/).find((name) => NO_HIGHLIGHT.test(name) || hljs.getLanguage(name))
}

/**
 * Highlighted blocks of the reply streaming in, keyed by class names, the
 * parent's class names and the full text (no hash, no truncation). Each flush
 * renders the whole reply again, so a finished block comes back as plain code
 * every frame: it takes its highlighting from here instead of running
 * highlight.js again.
 *
 * The rule: nothing is evicted while a stream is live, since the cache is
 * emptied whenever a stream starts or ends (resetStreamingHighlight). Instead
 * the text kept (keys and highlighted HTML) has a ceiling: a block is only
 * highlighted if the cache plus its key still fits under it, and one that
 * does not stays plain until the final pass. The cache only grows during a
 * stream, so a block left out once is left out on every frame, and a block
 * highlighted once is a hit on every frame after: no block is highlighted
 * twice, and memory stays under the ceiling plus one block's markup.
 */
const streamedBlocks = new Map<string, { html: string; className: string }>()
const STREAMED_CHARS_MAX = 4_000_000
let streamedCharsMax = STREAMED_CHARS_MAX
let streamedChars = 0

function highlightOnce(code: HTMLElement): void {
  // Already marked: not highlighted here, so nothing of it is kept.
  if (code.dataset.highlighted) return
  const key = JSON.stringify([
    code.className,
    (code.parentNode as Element | null)?.className ?? '',
    code.textContent ?? '',
  ])
  const done = streamedBlocks.get(key)
  if (done) {
    // highlight.js's own output for this very text, as highlightElement left it.
    code.innerHTML = done.html
    code.className = done.className
    code.dataset.highlighted = 'yes'
    return
  }
  if (streamedChars + key.length > streamedCharsMax) return
  try {
    hljs.highlightElement(code)
  } catch {
    // Unknown language aliases degrade to readable, unhighlighted code.
  }
  // Unmarked before the call, so `yes` means highlightElement wrote this HTML.
  if (code.dataset.highlighted !== 'yes') return
  streamedBlocks.set(key, { html: code.innerHTML, className: code.className })
  streamedChars += key.length + code.innerHTML.length
}

/** Empty the streaming cache: a stream started, ended or was dropped. */
export function resetStreamingHighlight(): void {
  streamedBlocks.clear()
  streamedChars = 0
}

/** Set the streaming cache's ceiling (the default when omitted), for tests. */
export function setStreamingHighlightCeiling(chars = STREAMED_CHARS_MAX): void {
  streamedCharsMax = chars
}

/** What the streaming cache holds, for tests. */
export function streamingHighlightCacheSize(): { blocks: number; chars: number } {
  return { blocks: streamedBlocks.size, chars: streamedChars }
}

/**
 * Highlighting for a reply still streaming in; `source` is the Markdown just
 * rendered into `container`. A block that names its language is highlighted
 * once its closing fence has arrived; the block still being written stays
 * plain escaped code, and guessing the language of an unnamed block waits for
 * bindHighlight when the reply ends.
 */
export function bindStreamingHighlight(container: HTMLElement, source: string): void {
  const blocks = [...container.querySelectorAll<HTMLElement>('pre code')]
  // An open fence runs to the end of the text: it is the last block.
  const open = blocks.length > 0 && endsInsideOpenFence(source) ? blocks.pop() : undefined
  for (const code of blocks) {
    const language = blockLanguage(code)
    if (language && !NO_HIGHLIGHT.test(language)) highlightOnce(code)
  }
  // A block left plain gets the class bindHighlight will give it, which is
  // what pads and colours its box, so it does not move when it is highlighted.
  for (const code of open ? [...blocks, open] : blocks) {
    if (code.classList.contains('hljs')) continue
    if (!NO_HIGHLIGHT.test(blockLanguage(code) ?? '')) code.classList.add('hljs')
  }
}

export const chatMarkdown: MarkdownDep = {
  render,
  bindCopy,
  bindHighlight,
  bindStreamingHighlight,
  resetStreamingHighlight,
}
