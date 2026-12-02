// What a code block's Copy button puts on the clipboard.
//
// A reply often hands over text to paste elsewhere (an email, a message) in a
// plain fenced block, and the model hard-wraps it at its own column. Copied
// verbatim, every line break lands in the email. For a block with no language
// (or text / markdown) that reads as wrapped prose, the Copy button joins the
// lines the wrap broke and keeps the breaks the author meant: blank lines, list
// items, headings, quotes and short lines. Anything that looks like code,
// a table or aligned columns is copied exactly as shown.

/** Languages whose blocks may hold prose; any other block copies verbatim. */
const PROSE_LANGUAGES = new Set(['', 'text', 'txt', 'plain', 'plaintext', 'markdown', 'md'])

/** Narrower than this and the lines were not wrapped to a column. */
const MIN_WRAP_WIDTH = 50

/** How close to the widest line a line must reach to count as filled to the wrap. */
const NEAR_WIDTH = 10

/** `- item`, `* item`, `1. item`, `2) item`: a new line, never a continuation. */
const LIST_ITEM = /^\s*(?:[-*+•]|\d{1,3}[.)])\s+/

/** A heading or a quote stands on its own line. */
const STANDALONE = /^\s*(?:#{1,6}\s|>)/

/**
 * A line that marks the block as code, a table or aligned text: a line ending
 * in a brace, bracket or backslash; a prompt, shebang, comment, fence, pipe or
 * tag at its start; a tab; box drawing; an operator; or a run of spaces inside
 * the line that is not the gap after a sentence.
 */
const NOT_PROSE =
  /[{}([\\]\s*$|^\s*(?:\$\s|#!|\/\/|```|~~~|\||<\/?[a-z])|\t|[─-╿]|=>|==|&&|\|\||[^.!?:\s] {2,}\S/i

/** The text a code block's Copy button should put on the clipboard. */
export function codeCopyText(code: string, language = ''): string {
  if (!PROSE_LANGUAGES.has(language.trim().toLowerCase())) return code
  const lines = code.split(/\r?\n/).map((line) => line.trimEnd())
  if (lines.some((line) => NOT_PROSE.test(line))) return code
  const width = Math.max(...lines.map((line) => line.length))
  if (width < MIN_WRAP_WIDTH) return code
  // A wrap fills line after line to the column; one long line alone is no wrap.
  if (lines.filter((line) => line.length >= width - NEAR_WIDTH).length < 2) return code

  const out: string[] = []
  // The previous source line while it can still take a continuation.
  let previous: string | null = null
  // The indent a continuation of the open paragraph or list item starts at.
  let indent = 0
  let joined = false
  for (const line of lines) {
    if (line === '') {
      out.push('')
      previous = null
      continue
    }
    const content = line.trimStart()
    const lead = line.length - content.length
    const item = LIST_ITEM.exec(line)
    const standalone = STANDALONE.test(line)
    const firstWord = content.split(/\s/, 1)[0] ?? ''
    // Wrapped, not broken on purpose: the next word would not have fit on the
    // previous line, and the line carries on at the paragraph's indent.
    const wrapped =
      previous !== null &&
      !item &&
      !standalone &&
      lead === indent &&
      previous.length + 1 + firstWord.length > width
    if (wrapped) {
      out[out.length - 1] += ` ${content}`
      joined = true
    } else {
      out.push(line)
      indent = item ? item[0].length : lead
    }
    previous = standalone ? null : line
  }
  return joined ? out.join('\n') : code
}
