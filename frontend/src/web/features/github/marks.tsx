import { Fragment, type ReactNode } from 'react'
import '@/web/styles/marks.css'

// Text nobody here wrote (file names, lines, output, what the agent says), shown
// as it is: what shows nothing or turns the direction around gets a visible mark
// instead. Unlike `plain`, nothing is left out: the owner decides on this text.

/**
 * What the gateway flags as `hidden_text` (`agentos/work/change.py`, `_HIDDEN`), so a
 * flagged file always has a mark to find, and every carriage return.
 * `tests/test_console_hidden_text.py` compares the two.
 */
const HIDDEN =
  /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u2028-\u202e\u2060-\u206f\u3164\ufe00-\ufe0e\ufeff\uffa0\ufff9-\ufffb\u{e0000}-\u{e0fff}]|\ufe0f{2,}/gu
/** In a name, a line break and a tab are out of place as well. */
const BREAKS = /[\t\n]/g

const NAMES: Record<number, string> = { 0x09: 'TAB', 0x0a: 'LF', 0x0d: 'CR', 0x1b: 'ESC' }

function label(character: string): string {
  const code = character.codePointAt(0)!
  return NAMES[code] ?? `U+${code.toString(16).toUpperCase().padStart(4, '0')}`
}

/** Text and, after it, one hidden character with how often it stands there in a row. */
interface Piece {
  text: string
  mark: string
  times: number
}

/** *text* cut at its hidden characters: a line may hold hundreds of thousands of one. */
function pieces(text: string, name: boolean): Piece[] {
  const found = [...text.matchAll(HIDDEN), ...(name ? text.matchAll(BREAKS) : [])].sort(
    (a, b) => a.index - b.index,
  )
  const cut: Piece[] = []
  let at = 0
  for (const match of found) {
    const before = text.slice(at, match.index)
    for (const [i, character] of [...match[0]].entries()) {
      const mark = label(character)
      const last = cut.at(-1)
      if (last?.mark === mark && (i > 0 || !before)) last.times++
      else cut.push({ text: i ? '' : before, mark, times: 1 })
    }
    at = match.index + match[0].length
  }
  cut.push({ text: text.slice(at), mark: '', times: 0 })
  return cut
}

const said = ({ mark, times }: Piece) => (times > 1 ? `${mark} ×${times}` : mark)

/** Whether *text* has a character that gets a mark. */
export function hasMarks(text: string): boolean {
  return text.search(HIDDEN) >= 0
}

/** *text* with its hidden characters spelled out, for a label: `safe[U+202E]gnp.exe`. */
export function spelled(text: string): string {
  return pieces(text, true)
    .map((piece) => (piece.mark ? `${piece.text}[${said(piece)}]` : piece.text))
    .join('')
}

/**
 * *children* as plain text with a mark for each hidden character. *name*: it is one
 * line, a file name or a title, so a line break and a tab get one too.
 */
export function Shown({ children, name = false }: { children: string; name?: boolean }): ReactNode {
  const cut = pieces(children, name)
  if (cut.length === 1) return children
  return cut.map((piece, i) => (
    <Fragment key={i}>
      {piece.text}
      {piece.mark ? <span className="gr-mark">{said(piece)}</span> : null}
    </Fragment>
  ))
}

/**
 * *children*, a text of several lines, with a box for each of them: whatever a line
 * holds, it cannot be drawn over the next one.
 */
export function ShownLines({ children }: { children: string }): ReactNode {
  // The end of the last line is no line of its own.
  const lines = children.replace(/\n$/, '').split('\n')
  return lines.map((line, i) => (
    <span key={i} className="gr-row">
      <Shown>{line}</Shown>
      {i < lines.length - 1 ? '\n' : null}
    </span>
  ))
}
