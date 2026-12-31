import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

const SRC = join(process.cwd(), 'src')

function files(dir: string, ending: RegExp): string[] {
  return readdirSync(dir, { recursive: true, encoding: 'utf8' })
    .filter((name) => ending.test(name) && !/\.test\.tsx?$/.test(name))
    .map((name) => join(dir, name))
}

/** Text sizes in px, except the 16px floor iOS needs on inputs. */
function pixelSizes(css: string): string[] {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, '')
  const sizes = plain.match(/(?:^|[\s;{])(?:font-size|--text-[a-z]+)\s*:[^;}]*/g) ?? []
  return sizes.map((s) => s.trim()).filter((s) => /\dpx/.test(s.replace('max(16px, ', '')))
}

// A text size in px ignores the browser's default font size.
describe('text sizes', () => {
  it('finds a size in px', () => {
    expect(pixelSizes('a { font-size: 12px; } b { font-size: max(16px, 1rem) }')).toEqual([
      'font-size: 12px',
    ])
    expect(pixelSizes(':root { --text-ui: 14px; --text-scale: 1 }')).toEqual(['--text-ui: 14px'])
  })

  it('are in rem in the console stylesheets', () => {
    const css = [
      ...files(join(SRC, 'web'), /\.css$/),
      join(SRC, 'views', 'diff-notes', 'noted-diff.css'),
    ]
    expect(css.length).toBeGreaterThan(5)
    const found = css.flatMap((path) =>
      pixelSizes(readFileSync(path, 'utf8')).map((size) => `${path}: ${size}`),
    )
    expect(found).toEqual([])
  })

  it('are in rem in the console components', () => {
    const found = files(join(SRC, 'web'), /\.tsx?$/).flatMap((path) =>
      (readFileSync(path, 'utf8').match(/\btext-\[[\d.]+px\]/g) ?? []).map((c) => `${path}: ${c}`),
    )
    expect(found).toEqual([])
  })
})
