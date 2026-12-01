import { describe, expect, it } from 'vitest'
import { HIGHLIGHT_MAX_CHARS } from '@/lib/workspace-files'
import { blockSize, diffBlocks, highlightDiffBlocks } from './diff-blocks'

describe('diffBlocks', () => {
  it('cuts at whole lines and joins back to the text without its last newline', () => {
    const text = `${Array.from({ length: 5 }, (_, i) => `+${i}`).join('\n')}\n`
    const blocks = diffBlocks(text, 8, 2)
    expect(blocks.map((b) => b.text)).toEqual(['+0\n+1', '+2\n+3', '+4'])
    expect(blocks.map((b) => b.lines)).toEqual([2, 2, 1])
    expect(blocks.map((b) => b.text).join('\n')).toBe(text.slice(0, -1))
  })

  it('keeps a short diff in one block, and an empty one as one empty line', () => {
    expect(diffBlocks('+a\n-b', 8)).toEqual([{ text: '+a\n-b', lines: 2, cols: 2 }])
    expect(diffBlocks('', 8)).toEqual([{ text: '', lines: 1, cols: 0 }])
  })

  it('measures the widest line with tabs expanded to the next stop', () => {
    expect(diffBlocks('+\tx\n+ab', 8)[0]!.cols).toBe(9)
    expect(diffBlocks('+\tx\n+ab', 4)[0]!.cols).toBe(5)
    expect(diffBlocks('+ab\tx', 4)[0]!.cols).toBe(5)
  })
})

describe('highlightDiffBlocks', () => {
  it('colours each block as the whole diff would be, without bidi controls', () => {
    const [block] = highlightDiffBlocks('@@ -1 +1 @@\n-a\n+b‮\n', 8)
    expect(block!.html).toContain('<span class="hljs-deletion">-a</span>')
    expect(block!.html).toContain('<span class="hljs-addition">+b</span>')
  })

  it('leaves a diff past the highlighter’s cap plain, as in one piece', () => {
    const line = `+${'x'.repeat(99)}`
    const text = Array.from({ length: HIGHLIGHT_MAX_CHARS / 100 + 1 }, () => line).join('\n')
    const blocks = highlightDiffBlocks(text, 8)
    expect(blocks.length).toBeGreaterThan(1)
    expect(blocks.every((b) => !b.html.includes('<span'))).toBe(true)
  })

  it('escapes markup in the text', () => {
    expect(highlightDiffBlocks('+<img src=x onerror=1>', 8)[0]!.html).not.toContain('<img')
  })
})

describe('blockSize', () => {
  it('gives a skipped block its widest line and its line count', () => {
    expect(blockSize({ text: '', lines: 200, cols: 81 })).toEqual({
      '--diff-cols': 81,
      '--diff-lines': 200,
    })
  })
})
