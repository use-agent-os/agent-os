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
  /** The block's lines, joined by `\n`, without a trailing one. */
  text: string
  lines: number
  /** Its widest line in columns (tabs expanded), for the block's size while it is skipped. */
  cols: number
}

function columns(line: string, tabSize: number): number {
  let col = 0
  for (const char of line) col = char === '\t' ? col + tabSize - (col % tabSize) : col + 1
  return col
}

/** `text` in blocks of `size` lines; the blocks joined by `\n` give back `text` minus one trailing newline. */
export function diffBlocks(text: string, tabSize: number, size = DIFF_BLOCK_LINES): DiffBlock[] {
  const lines = (text.endsWith('\n') ? text.slice(0, -1) : text).split('\n')
  const blocks: DiffBlock[] = []
  for (let at = 0; at < lines.length; at += size) {
    const slice = lines.slice(at, at + size)
    blocks.push({
      text: slice.join('\n'),
      lines: slice.length,
      cols: Math.max(0, ...slice.map((line) => columns(line, tabSize))),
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

/**
 * A block's size while it is skipped, for the stylesheet's
 * `contain-intrinsic-size`: its widest line, and a line height per line.
 */
export function blockSize(block: DiffBlock): CSSProperties {
  return { '--diff-cols': block.cols, '--diff-lines': block.lines } as CSSProperties
}
