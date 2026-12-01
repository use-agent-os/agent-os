// A diff cut into blocks of lines, so the panel lays out only the blocks near
// the viewport (`content-visibility: auto`) while every line stays in the
// document for find, select and copy. Shared by both consoles.

import type { CSSProperties } from 'react'
import { highlightSource } from '@/lib/code-highlight'
import { HIGHLIGHT_MAX_CHARS } from '@/lib/workspace-files'
import { plain } from './text'

/** Lines per block: small enough to skip most of a long diff, large enough to stay few. */
export const DIFF_BLOCK_LINES = 200

export interface DiffBlock {
  /** The block's lines, each with its line feed: the blocks' texts in a row are the diff. */
  text: string
  lines: number
  /** Its widest line, and that line's columns (tabs expanded, wide glyphs as two). */
  widest: string
  cols: number
}

// Glyphs a monospace stack draws about two columns wide: CJK, Hangul,
// fullwidth forms, emoji.
const WIDE =
  /[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe4f\uff00-\uff60\uffe0-\uffe6]|\p{Extended_Pictographic}/u

function columns(line: string, tabSize: number): number {
  let col = 0
  for (const char of line) {
    if (char === '\t') col += tabSize - (col % tabSize)
    else col += char.codePointAt(0)! >= 0x1100 && WIDE.test(char) ? 2 : 1
  }
  return col
}

/**
 * `text` in blocks of `size` lines. Every line keeps its line feed, so a
 * blank line at a block's end still takes its row and the blocks' texts in a
 * row give back `text`. A carriage return, alone or before a line feed, is
 * one line break, as the HTML parser reads it.
 */
export function diffBlocks(text: string, tabSize: number, size = DIFF_BLOCK_LINES): DiffBlock[] {
  const source = text.replace(/\r\n?/g, '\n')
  if (!source) return []
  const ended = source.endsWith('\n')
  const lines = (ended ? source.slice(0, -1) : source).split('\n')
  const step = Math.max(1, Math.floor(size) || 1)
  const blocks: DiffBlock[] = []
  for (let at = 0; at < lines.length; at += step) {
    const end = Math.min(lines.length, at + step)
    let widest = lines[at]!
    let cols = columns(widest, tabSize)
    for (let i = at + 1; i < end; i++) {
      const n = columns(lines[i]!, tabSize)
      if (n > cols) [widest, cols] = [lines[i]!, n]
    }
    const last = end === lines.length
    blocks.push({
      text: lines.slice(at, end).join('\n') + (last && !ended ? '' : '\n'),
      lines: end - at,
      widest,
      cols,
    })
  }
  return blocks
}

export interface HighlightedBlock extends DiffBlock {
  /** Escaped text in highlight.js's class-only spans (`highlightSource` sanitizes). */
  html: string
}

/**
 * The diff's blocks, highlighted one by one. The diff grammar is line by line,
 * so a block colours as it would inside the whole; a diff past the
 * highlighter's cap stays plain, as it did in one piece.
 */
export function highlightDiffBlocks(text: string, tabSize: number): HighlightedBlock[] {
  // Display only: bidi controls could make a file name in the diff read as another.
  const shown = plain(text)
  const language = shown.length > HIGHLIGHT_MAX_CHARS ? undefined : 'diff'
  return diffBlocks(shown, tabSize).map((block) => ({
    ...block,
    html: highlightSource(block.text, language),
  }))
}

/** A block's height while it is skipped, for the stylesheet's `contain-intrinsic-block-size`. */
export function blockSize(block: DiffBlock): CSSProperties {
  return { '--diff-lines': block.lines } as CSSProperties
}

/**
 * The diff's widest line. The stylesheet lays it out once, unseen, on the
 * `pre` (`data-widest`), so the diff is as wide as it will get before the
 * skipped blocks are drawn and the horizontal scroll range stays put.
 */
export function widestLine(blocks: DiffBlock[]): string {
  let at: DiffBlock | undefined
  for (const block of blocks) if (!at || block.cols > at.cols) at = block
  return at?.widest ?? ''
}
