import { describe, expect, it } from 'vitest'
import { HIGHLIGHT_MAX_CHARS } from '@/lib/workspace-files'
import { blockSize, diffBlocks, highlightDiffBlocks, widestLine } from './diff-blocks'

const texts = (blocks: { text: string }[]) => blocks.map((b) => b.text)

describe('diffBlocks', () => {
  it('cuts at whole lines, each with its line feed, and the texts in a row are the diff', () => {
    const text = `${Array.from({ length: 5 }, (_, i) => `+${i}`).join('\n')}\n`
    const blocks = diffBlocks(text, 8, 2)
    expect(texts(blocks)).toEqual(['+0\n+1\n', '+2\n+3\n', '+4\n'])
    expect(blocks.map((b) => b.lines)).toEqual([2, 2, 1])
    expect(texts(blocks).join('')).toBe(text)
  })

  it('keeps a diff without a last line feed as it came', () => {
    expect(diffBlocks('+a\n-b', 8)).toEqual([{ text: '+a\n-b', lines: 2, widest: '+a', cols: 2 }])
    expect(texts(diffBlocks('+a\n-b\n+c', 8, 2))).toEqual(['+a\n-b\n', '+c'])
    expect(diffBlocks('', 8)).toEqual([])
  })

  it('gives a blank line at a block’s end, start, or alone in the last block its row', () => {
    // Lines 199 and 200 are blank, and so is the 401st, alone in its block.
    const lines = Array.from({ length: 401 }, (_, i) => `+line ${i}`)
    lines[199] = lines[200] = lines[400] = ''
    const text = `${lines.join('\n')}\n`
    const blocks = diffBlocks(text, 8)
    expect(blocks.map((b) => b.lines)).toEqual([200, 200, 1])
    expect(blocks[0]!.text.endsWith('+line 198\n\n')).toBe(true)
    expect(blocks[1]!.text.startsWith('\n+line 201\n')).toBe(true)
    expect(blocks[2]!.text).toBe('\n')
    expect(texts(blocks).join('')).toBe(text)
  })

  it('reads a carriage return, alone or before a line feed, as one line break', () => {
    const blocks = diffBlocks('+a\r\n+bb\r\n+c\rd\n', 8, 2)
    expect(texts(blocks)).toEqual(['+a\n+bb\n', '+c\nd\n'])
    expect(blocks.map((b) => b.lines)).toEqual([2, 2])
    expect(blocks.map((b) => b.cols)).toEqual([3, 2])
  })

  it('measures the widest line with tabs expanded and wide glyphs as two columns', () => {
    expect(diffBlocks('+\tx\n+ab', 8)[0]).toMatchObject({ widest: '+\tx', cols: 9 })
    expect(diffBlocks('+\tx\n+ab', 4)[0]!.cols).toBe(5)
    expect(diffBlocks('+ab\tx', 4)[0]!.cols).toBe(5)
    expect(diffBlocks('+abcd\n+漢字😀', 8)[0]).toMatchObject({ widest: '+漢字😀', cols: 7 })
  })

  it('takes any block size: one line at least, and more lines than a call can spread', () => {
    for (const size of [0, -3, 0.5, Number.NaN])
      expect(texts(diffBlocks('+a\n+b\n', 8, size))).toEqual(['+a\n', '+b\n'])
    const text = '+x\n'.repeat(300_000)
    const [block, ...rest] = diffBlocks(text, 8, 1_000_000)
    expect(rest).toEqual([])
    expect(block).toMatchObject({ lines: 300_000, cols: 2 })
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
  it('gives a skipped block its line count', () => {
    expect(blockSize({ text: '', lines: 200, widest: '', cols: 81 })).toEqual({
      '--diff-lines': 200,
    })
  })
})

describe('widestLine', () => {
  it('is the widest line of all the blocks, the first of equals, or nothing', () => {
    expect(widestLine(diffBlocks('+a\n+bbb\n+cc\n+ddd\n', 8, 2))).toBe('+bbb')
    expect(widestLine([])).toBe('')
  })
})
