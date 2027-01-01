import { readFileSync } from 'node:fs'
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { WorkingDots } from './WorkingDots'

const css = readFileSync('src/web/styles/chat-thread.css', 'utf8')
const base = readFileSync('src/web/styles/base.css', 'utf8')
const dot = /\.chat-dots > span \{([^}]*)\}/.exec(css)![1]!

describe('WorkingDots', () => {
  it('is eight dots that assistive technology does not hear of', () => {
    const { container } = render(<WorkingDots />)
    const dots = container.querySelector('.chat-dots')!
    expect(dots.children).toHaveLength(8)
    expect(dots).toHaveAttribute('aria-hidden', 'true')
    expect(dots).toHaveTextContent('')
  })

  it('lights them clockwise: along the top row, then back along the bottom one', () => {
    const places = [...css.matchAll(/\.chat-dots > :nth-child\((\d)\) \{\s*--dot: (\d);/g)]
    const way = places.sort((a, b) => Number(a[2]) - Number(b[2])).map((m) => Number(m[1]))
    expect(way).toEqual([1, 2, 3, 4, 8, 7, 6, 5])
  })

  it('moves only by opacity, and stands still and whole with reduced motion', () => {
    const { container } = render(<WorkingDots />)
    const frames = /@keyframes chat-dot \{([^]*?)\n\}/.exec(css)![1]!
    expect(frames.match(/[\w-]+(?=:)/g)!.every((name) => name === 'opacity')).toBe(true)
    // Reduced motion plays it once in no time (base.css). Without a fill mode a dot is
    // then at its own opacity, and `motion-status` would keep it going.
    expect(base).toMatch(/animation-duration: 0s !important;[^}]*iteration-count: 1 !important/)
    expect(dot).not.toMatch(/both|forwards|fill-mode|opacity/)
    expect(container.querySelector('.motion-status')).toBeNull()
  })
})
