import { describe, expect, it } from 'vitest'
import {
  clockTime,
  fill,
  liveState,
  revealSelected,
  richParts,
  rovingTarget,
  watchFade,
} from './logic'

describe('liveState', () => {
  it('is paused when not watched, whatever the last read did', () => {
    expect(liveState(false, null)).toBe('paused')
    expect(liveState(false, 'boom')).toBe('paused')
  })
  it('is live while watched and reads land, not updating when the last one failed', () => {
    expect(liveState(true, null)).toBe('live')
    expect(liveState(true, 'boom')).toBe('stalled')
  })
})

describe('clockTime', () => {
  it('is HH:MM:SS, 24-hour, zero-padded', () => {
    expect(clockTime(new Date(2026, 10, 29, 9, 5, 7))).toBe('09:05:07')
    expect(clockTime(new Date(2026, 10, 29, 14, 32, 8))).toBe('14:32:08')
  })
})

describe('fill', () => {
  it('replaces placeholders literally, leaving unknown ones', () => {
    expect(fill('Could not do that: {message}', { message: 'cost $& and $1' })).toBe(
      'Could not do that: cost $& and $1',
    )
    expect(fill('{a} and {b}', { a: 'x' })).toBe('x and {b}')
  })
})

describe('richParts', () => {
  it('cuts a string at its code spans', () => {
    expect(richParts('Set <code>browser.enabled = true</code> in the file.')).toEqual([
      { code: false, text: 'Set ' },
      { code: true, text: 'browser.enabled = true' },
      { code: false, text: ' in the file.' },
    ])
    expect(richParts('plain')).toEqual([{ code: false, text: 'plain' }])
  })
})

describe('rovingTarget', () => {
  it('moves and wraps with the arrows, jumps with Home and End, ignores other keys', () => {
    expect(rovingTarget('ArrowRight', 0, 3)).toBe(1)
    expect(rovingTarget('ArrowRight', 2, 3)).toBe(0)
    expect(rovingTarget('ArrowLeft', 0, 3)).toBe(2)
    expect(rovingTarget('Home', 2, 3)).toBe(0)
    expect(rovingTarget('End', 0, 3)).toBe(2)
    expect(rovingTarget('Enter', 0, 3)).toBeNull()
    expect(rovingTarget('ArrowRight', 0, 0)).toBeNull()
  })
})

describe('watchFade', () => {
  function strip(scroll: number, client: number) {
    const el = document.createElement('div')
    let left = 0
    Object.defineProperty(el, 'clientWidth', { get: () => client })
    Object.defineProperty(el, 'scrollWidth', { get: () => scroll })
    Object.defineProperty(el, 'scrollLeft', {
      get: () => left,
      set: (v: number) => (left = v),
    })
    return {
      el,
      scrollTo: (v: number) => ((left = v), el.dispatchEvent(new Event('scroll'))),
    }
  }

  it('has no fade while everything fits', () => {
    const { el } = strip(200, 300)
    const stop = watchFade(el)
    expect(el.dataset.fade).toBeUndefined()
    stop()
  })

  it('fades the side that hides tabs, and stops listening when stopped', () => {
    const { el, scrollTo } = strip(500, 200)
    const stop = watchFade(el)
    expect(el.dataset.fade).toBe('end')
    scrollTo(100)
    expect(el.dataset.fade).toBe('both')
    scrollTo(300)
    expect(el.dataset.fade).toBe('start')
    stop()
    scrollTo(0)
    expect(el.dataset.fade).toBe('start')
  })

  it('follows the content: tabs added or removed re-measure the fade', async () => {
    let scroll = 200
    const el = document.createElement('div')
    Object.defineProperty(el, 'clientWidth', { get: () => 300 })
    Object.defineProperty(el, 'scrollWidth', { get: () => scroll })
    const stop = watchFade(el)
    expect(el.dataset.fade).toBeUndefined()
    scroll = 900
    el.appendChild(document.createElement('button'))
    await Promise.resolve()
    expect(el.dataset.fade).toBe('end')
    scroll = 280
    el.lastElementChild!.remove()
    await Promise.resolve()
    expect(el.dataset.fade).toBeUndefined()
    stop()
  })
})

describe('revealSelected', () => {
  const rect = (left: number, right: number) => ({ left, right }) as DOMRect
  function strip(tabs: number, selected: number) {
    const el = document.createElement('div')
    el.getBoundingClientRect = () => rect(0, 300)
    for (let i = 0; i < tabs; i += 1) {
      const tab = document.createElement('button')
      tab.setAttribute('aria-selected', String(i === selected))
      // 100 px a tab, shifted by how far the strip is scrolled.
      tab.getBoundingClientRect = () => rect(i * 100 - el.scrollLeft, i * 100 + 100 - el.scrollLeft)
      el.appendChild(tab)
    }
    return el
  }

  it('scrolls the strip, and only the strip, until the selected tab shows', () => {
    const el = strip(20, 12)
    revealSelected(el)
    // Its right edge lands inside the strip, clear of the fade.
    expect(el.scrollLeft).toBe(1300 - 300 + 18)
    const back = strip(20, 1)
    back.scrollLeft = 1000
    revealSelected(back)
    expect(back.scrollLeft).toBe(100 - 18)
  })

  it('leaves a strip alone when the selected tab already shows', () => {
    const el = strip(20, 1)
    revealSelected(el)
    expect(el.scrollLeft).toBe(0)
  })
})
