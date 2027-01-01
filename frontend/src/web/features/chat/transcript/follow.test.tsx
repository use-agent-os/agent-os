import '@/test/web'
import { act, render } from '@testing-library/react'
import { useEffect } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { NEAR_END_PX, useFollowScroll, type FollowScroll } from './follow'

/** A scroller whose geometry the test controls (jsdom has no layout). */
function fakeScroller() {
  const el = document.createElement('div')
  let scrollHeight = 1000
  let clientHeight = 400
  let scrollTop = 0
  Object.defineProperties(el, {
    scrollHeight: { get: () => scrollHeight },
    clientHeight: { get: () => clientHeight },
    offsetHeight: { get: () => clientHeight },
    scrollTop: {
      get: () => scrollTop,
      set: (v: number) => {
        scrollTop = Math.max(0, Math.min(v, scrollHeight - clientHeight))
      },
    },
  })
  el.scrollTo = ((opts: ScrollToOptions) => {
    el.scrollTop = opts.top ?? 0
  }) as typeof el.scrollTo
  return {
    el,
    grow(by: number) {
      scrollHeight += by
    },
    /** Change the height the way layout does: scrollTop is clamped, no event. */
    setHeight(h: number) {
      scrollHeight = h
      scrollTop = Math.max(0, Math.min(scrollTop, scrollHeight - clientHeight))
    },
    /** The view itself gets shorter or taller (the composer below it grows). */
    setClientHeight(h: number) {
      clientHeight = h
      scrollTop = Math.max(0, Math.min(scrollTop, scrollHeight - clientHeight))
    },
    userScroll(to: number) {
      el.scrollTop = to
      el.dispatchEvent(new Event('scroll'))
    },
    get top() {
      return scrollTop
    },
    get bottom() {
      return scrollHeight - clientHeight
    },
  }
}

function Harness({
  el,
  version,
  onApi,
}: {
  el: HTMLElement
  version: number
  onApi: (api: FollowScroll) => void
}) {
  const api = useFollowScroll(version)
  useEffect(() => {
    api.ref(el)
  }, [api, el])
  onApi(api)
  return null
}

/** Captures the hook's ResizeObserver so a test can report a size change. */
function captureResizeObserver() {
  const observers: Array<{ callback: () => void; targets: Element[] }> = []
  class Captured {
    targets: Element[] = []
    constructor(public callback: () => void) {
      observers.push(this)
    }
    observe(target: Element) {
      this.targets.push(target)
    }
    unobserve() {}
    disconnect() {
      this.targets = []
    }
  }
  vi.stubGlobal('ResizeObserver', Captured)
  return {
    /** The content was laid out again (a turn rendered at its real height). */
    resized() {
      for (const o of observers) if (o.targets.length) o.callback()
    },
    observed: () => observers.flatMap((o) => o.targets),
  }
}

/** Turns of the given heights in the scroller, laid out from its top. */
function layTurns(s: ReturnType<typeof fakeScroller>, turns: Record<string, number>) {
  const known = new Map(Array.from(s.el.children, (el) => [el.id, el]))
  const rect = (top: number, height: number) => ({ top, bottom: top + height }) as DOMRect
  s.el.getBoundingClientRect = () => rect(0, 0)
  let at = 0
  const next = Object.entries(turns).map(([id, height]) => {
    const el = known.get(id) ?? document.createElement('article')
    el.id = id
    const start = at
    el.getBoundingClientRect = () => rect(start - s.top, height)
    at += height
    return el
  })
  s.el.replaceChildren(...next)
  s.setHeight(at)
}

async function frame() {
  await act(() => new Promise((r) => requestAnimationFrame(() => r(null))))
}

describe('useFollowScroll', () => {
  it('follows new content while the reader is at the end', async () => {
    const s = fakeScroller()
    let api!: FollowScroll
    const { rerender } = render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    s.grow(300)
    rerender(<Harness el={s.el} version={1} onApi={(a) => (api = a)} />)
    expect(s.top).toBe(s.bottom)
    expect(api.following).toBe(true)
  })

  it('keeps the reading position while paused, and shows Latest', async () => {
    const s = fakeScroller()
    let api!: FollowScroll
    const { rerender } = render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    act(() => s.userScroll(100))
    expect(api.following).toBe(false)
    s.grow(500)
    rerender(<Harness el={s.el} version={1} onApi={(a) => (api = a)} />)
    expect(s.top).toBe(100)
    expect(api.showLatest).toBe(true)
  })

  it('resumes on send (or Latest) and follows again', async () => {
    const s = fakeScroller()
    let api!: FollowScroll
    const { rerender } = render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    act(() => s.userScroll(50))
    act(() => api.resume())
    expect(s.top).toBe(s.bottom)
    await frame()
    s.grow(200)
    rerender(<Harness el={s.el} version={2} onApi={(a) => (api = a)} />)
    expect(s.top).toBe(s.bottom)
    expect(api.showLatest).toBe(false)
  })

  it('keeps the message being read in place when older entries load above', async () => {
    const s = fakeScroller()
    let api!: FollowScroll
    render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    act(() => s.userScroll(0))
    const done = api.preserveOnPrepend()
    s.grow(800)
    done()
    expect(s.top).toBe(800)
  })

  describe('when a history reload rebuilds the turns above a paused reader', () => {
    async function reading(turns: Record<string, number>, top: number) {
      const s = fakeScroller()
      layTurns(s, turns)
      let api!: FollowScroll
      const onApi = (a: FollowScroll) => (api = a)
      const { rerender } = render(<Harness el={s.el} version={0} onApi={onApi} />)
      await frame()
      act(() => s.userScroll(top))
      expect(api.following).toBe(false)
      return {
        s,
        reload(next: Record<string, number>) {
          layTurns(s, next)
          rerender(<Harness el={s.el} version={0} onApi={onApi} />)
        },
      }
    }

    it('keeps the turn being read in place when earlier ones are gone', async () => {
      const { s, reload } = await reading({ a: 900, b: 700, c: 600, d: 2000 }, 1700)
      // 100 px into c.
      reload({ summary: 200, c: 600, d: 2000 })
      expect(s.top).toBe(300)
    })

    it('also when the shorter content clamps the scroll position first', async () => {
      const { s, reload } = await reading({ a: 3000, b: 600, c: 600 }, 3100)
      reload({ b: 600, c: 600 })
      expect(s.top).toBe(100)
    })

    it('goes by the next turn when the one being read was rebuilt', async () => {
      const { s, reload } = await reading({ a: 900, b: 700, c: 2000 }, 1000)
      reload({ a: 900, 'b-again': 400, c: 2000 })
      expect(s.top).toBe(700)
    })

    it('moves nothing when the change is below, or no turn of the view is left', async () => {
      const { s, reload } = await reading({ a: 900, b: 700, c: 600 }, 1000)
      reload({ a: 900, b: 700, c: 600, d: 5000 })
      expect(s.top).toBe(1000)
      reload({ x: 900, y: 5000 })
      expect(s.top).toBe(1000)
    })

    it('does not take back a scroll whose event has not come yet', async () => {
      const { s, reload } = await reading({ a: 900, b: 700, c: 2000 }, 1000)
      s.el.scrollTop = 950
      reload({ a: 600, b: 700, c: 2000 })
      expect(s.top).toBe(650)
    })
  })

  it('offers Latest whenever a paused reader is away from the end', async () => {
    const s = fakeScroller()
    let api!: FollowScroll
    render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    // No new content: being away from the end is enough.
    act(() => s.userScroll(300))
    expect(api.following).toBe(false)
    expect(api.showLatest).toBe(true)
    act(() => s.userScroll(s.bottom))
    expect(api.following).toBe(true)
    expect(api.showLatest).toBe(false)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('keeps the end in view when the content changes size while following', async () => {
    // Settled turns render at their real height only near the viewport, so
    // jumping to the end changes the height again with no new content.
    const ro = captureResizeObserver()
    const s = fakeScroller()
    const content = document.createElement('div')
    s.el.appendChild(content)
    render(<Harness el={s.el} version={0} onApi={() => {}} />)
    await frame()
    expect(ro.observed()).toEqual([content, s.el])
    expect(s.top).toBe(s.bottom)
    s.grow(250)
    act(() => ro.resized())
    expect(s.top).toBe(s.bottom)
  })

  it('keeps the end in view when the view gets shorter while following', async () => {
    // Attachments or a long draft make the composer taller: the scroller
    // shrinks at the same scrollTop, which hid the newest content under it.
    const ro = captureResizeObserver()
    const s = fakeScroller()
    s.el.appendChild(document.createElement('div'))
    let api!: FollowScroll
    render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    expect(s.top).toBe(s.bottom)
    s.setClientHeight(250)
    act(() => ro.resized())
    expect(s.top).toBe(s.bottom)
    expect(api.following).toBe(true)
    expect(api.showLatest).toBe(false)
  })

  it('leaves a paused reader in place when the view gets shorter', async () => {
    const ro = captureResizeObserver()
    const s = fakeScroller()
    s.el.appendChild(document.createElement('div'))
    let api!: FollowScroll
    render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    act(() => s.userScroll(200))
    expect(api.following).toBe(false)
    s.setClientHeight(250)
    act(() => ro.resized())
    expect(s.top).toBe(200)
    expect(api.showLatest).toBe(true)
  })

  it('leaves a paused reader where they are when the content changes size', async () => {
    const ro = captureResizeObserver()
    const s = fakeScroller()
    s.el.appendChild(document.createElement('div'))
    let api!: FollowScroll
    render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    act(() => s.userScroll(120))
    expect(api.following).toBe(false)
    s.grow(250)
    act(() => ro.resized())
    expect(s.top).toBe(120)
    expect(api.showLatest).toBe(true)
  })

  it('keeps following through a scroll down that has not reached the end yet', async () => {
    // A smooth scroll to Latest passes through positions short of the end.
    const s = fakeScroller()
    let api!: FollowScroll
    render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    act(() => s.userScroll(100))
    expect(api.following).toBe(false)
    act(() => api.resume())
    // The smooth scroll is still on its way when the content grows.
    s.grow(400)
    act(() => s.userScroll(700))
    expect(api.following).toBe(true)
    // Moving up from there is the reader pausing again.
    act(() => s.userScroll(650))
    expect(api.following).toBe(false)
  })

  it('keeps a following reader at the end when the finished turn lays out short for a frame', async () => {
    // A settled turn remounts with content-visibility: its first layout uses
    // the placeholder height, scrollTop is clamped, and the turn regrows to
    // the very height the ResizeObserver last saw, so it reports nothing.
    const ro = captureResizeObserver()
    const s = fakeScroller()
    s.el.appendChild(document.createElement('div'))
    let api!: FollowScroll
    const { rerender } = render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    s.grow(2000)
    rerender(<Harness el={s.el} version={1} onApi={(a) => (api = a)} />)
    act(() => ro.resized())
    expect(s.top).toBe(s.bottom)
    s.setHeight(1400)
    rerender(<Harness el={s.el} version={2} onApi={(a) => (api = a)} />)
    act(() => s.el.dispatchEvent(new Event('scroll')))
    s.setHeight(3000)
    await frame()
    await frame()
    expect(api.following).toBe(true)
    expect(s.top).toBe(s.bottom)
    expect(api.showLatest).toBe(false)
  })

  it('lets a wheel up right after a programmatic scroll win over the stream', async () => {
    const s = fakeScroller()
    let api!: FollowScroll
    const { rerender } = render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    s.grow(100)
    rerender(<Harness el={s.el} version={1} onApi={(a) => (api = a)} />)
    expect(s.top).toBe(s.bottom)
    // Same frame as that scroll to the end: the wheel lands, the first
    // scroll step is still close to the end.
    act(() => {
      s.el.dispatchEvent(new WheelEvent('wheel', { deltaY: -1500 }))
      s.userScroll(s.top - 30)
    })
    const reading = s.top
    s.grow(100)
    rerender(<Harness el={s.el} version={2} onApi={(a) => (api = a)} />)
    await frame()
    await frame()
    expect(api.following).toBe(false)
    expect(s.top).toBe(reading)
    expect(api.showLatest).toBe(true)
  })

  it('pauses on a scroll up that lands in the frame after a programmatic scroll', async () => {
    const s = fakeScroller()
    let api!: FollowScroll
    const { rerender } = render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    s.grow(500)
    rerender(<Harness el={s.el} version={1} onApi={(a) => (api = a)} />)
    act(() => s.userScroll(s.top - 400))
    const reading = s.top
    s.grow(100)
    rerender(<Harness el={s.el} version={2} onApi={(a) => (api = a)} />)
    expect(api.following).toBe(false)
    expect(s.top).toBe(reading)
  })

  it.each([
    ['PageUp', () => new KeyboardEvent('keydown', { key: 'PageUp' })],
    ['Home', () => new KeyboardEvent('keydown', { key: 'Home' })],
    ['ArrowUp', () => new KeyboardEvent('keydown', { key: 'ArrowUp' })],
  ])('pauses on %s in the log', async (_name, event) => {
    const s = fakeScroller()
    let api!: FollowScroll
    render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    act(() => {
      s.el.dispatchEvent(event())
    })
    expect(api.following).toBe(false)
  })

  it('pauses on a touch drag that scrolls up, not on one that scrolls down', async () => {
    const s = fakeScroller()
    let api!: FollowScroll
    render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    const touch = (type: string, y: number) => {
      const e = new Event(type) as Event & { touches: Array<{ clientY: number }> }
      Object.defineProperty(e, 'touches', { value: [{ clientY: y }] })
      s.el.dispatchEvent(e)
    }
    act(() => {
      touch('touchstart', 300)
      touch('touchmove', 250)
    })
    expect(api.following).toBe(true)
    act(() => touch('touchmove', 320))
    expect(api.following).toBe(false)
  })

  it('pauses on a scrollbar drag up even while still near the end', async () => {
    const s = fakeScroller()
    let api!: FollowScroll
    render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
    await frame()
    act(() => {
      s.el.dispatchEvent(new Event('pointerdown'))
      s.userScroll(s.bottom - 10)
    })
    expect(api.following).toBe(false)
    act(() => {
      window.dispatchEvent(new Event('pointerup'))
    })
  })

  describe('a fold the reader opens', () => {
    /** The reader at the end of the scroller, with a fold in it, and one inside that. */
    async function atTheEnd() {
      const resize = captureResizeObserver()
      const s = fakeScroller()
      const fold = document.createElement('div')
      const inner = document.createElement('div')
      fold.append(inner)
      s.el.append(fold)
      let api!: FollowScroll
      const view = render(<Harness el={s.el} version={0} onApi={(a) => (api = a)} />)
      await frame()
      expect(s.top).toBe(s.bottom)
      /** Opens it by this much, as Fold.tsx does: at its whole size first, then slowly. */
      const open = (by: number, part = fold) =>
        act(() => {
          s.grow(by)
          api.folds.opens(part)
          resize.resized()
        })
      const close = (by: number, part = fold) =>
        act(() => {
          expect(api.folds.closes(part)).toBe(true)
          s.grow(-by)
          s.userScroll(s.top)
          resize.resized()
          api.folds.closed(part)
        })
      const arrives = (version: number, by: number) => {
        s.grow(by)
        view.rerender(<Harness el={s.el} version={version} onApi={(a) => (api = a)} />)
      }
      const pressSpace = (on: HTMLElement) =>
        act(() => {
          on.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true }))
        })
      return { s, fold, inner, open, close, arrives, pressSpace, resize, api: () => api }
    }

    it('keeps its line where it was pressed, and offers Latest when the end is out of sight', async () => {
      const { s, open, api, arrives } = await atTheEnd()
      const before = s.top
      await open(300)
      expect(s.top).toBe(before)
      expect(api()).toMatchObject({ following: false, showLatest: true })
      arrives(1, 200)
      expect(s.top).toBe(before)
    })

    it('pauses nothing when the end is still in sight', async () => {
      const { s, open, api, arrives } = await atTheEnd()
      const before = s.top
      await open(NEAR_END_PX - 8)
      expect(s.top).toBe(before)
      expect(api()).toMatchObject({ following: true, showLatest: false })
      // The next words bring the view along again.
      arrives(1, 20)
      expect(s.top).toBe(s.bottom)
    })

    const high = (el: HTMLElement, height: number) =>
      Object.defineProperty(el, 'offsetHeight', { configurable: true, value: height })

    it('pauses at its line when it fits at first and grows by what it loads', async () => {
      const { s, fold, open, close, api, arrives, resize } = await atTheEnd()
      const before = s.top
      high(fold, 20)
      await open(20)
      expect(api().following).toBe(true)
      high(fold, 620)
      act(() => {
        s.grow(600)
        resize.resized()
      })
      expect(s.top).toBe(before)
      expect(api()).toMatchObject({ following: false, showLatest: true })
      arrives(1, 100)
      expect(s.top).toBe(before)
      await close(620)
      expect(api().following).toBe(true)
      expect(s.top).toBe(s.bottom)
    })

    it('pauses there too when the chat scrolls for the first time, and a scrollbar comes', async () => {
      const { s, fold, open, api, resize } = await atTheEnd()
      s.setHeight(400)
      const inner = vi.spyOn(s.el, 'clientWidth', 'get').mockReturnValue(1066)
      act(() => resize.resized())
      high(fold, 20)
      await open(0)
      expect(api().following).toBe(true)
      high(fold, 620)
      inner.mockReturnValue(1051)
      act(() => {
        s.grow(600)
        resize.resized()
      })
      expect(s.top).toBe(0)
      expect(api()).toMatchObject({ following: false, showLatest: true })
    })

    it('pauses at a fold that grows after the chat got another size', async () => {
      const { s, fold, open, api, resize } = await atTheEnd()
      high(fold, 20)
      await open(20)
      s.setClientHeight(390)
      act(() => resize.resized())
      const before = s.top
      high(fold, 620)
      act(() => {
        s.grow(600)
        resize.resized()
      })
      expect(s.top).toBe(before)
      expect(api()).toMatchObject({ following: false, showLatest: true })
    })

    it('gives the end back when the view gets lower, whatever was opened in the fold', async () => {
      const { s, fold, inner, open, api, resize } = await atTheEnd()
      s.setHeight(400)
      high(fold, 100)
      await open(0)
      // Details in it, and all of it still fits: no scroller has to do with it.
      high(inner, 80)
      high(fold, 180)
      await open(0, inner)
      // An approval, or a longer draft, below the chat.
      s.setClientHeight(270)
      act(() => resize.resized())
      expect(s.top).toBe(s.bottom)
      expect(api()).toMatchObject({ following: true, showLatest: false })
    })

    it('knows nothing of what grew before the reader came back to the end', async () => {
      const { s, fold, open, api, resize } = await atTheEnd()
      high(fold, 20)
      await open(20)
      act(() => s.userScroll(100))
      high(fold, 620)
      act(() => {
        s.grow(600)
        resize.resized()
        s.userScroll(s.bottom)
      })
      expect(api().following).toBe(true)
      act(() => {
        s.grow(200)
        resize.resized()
      })
      expect(s.top).toBe(s.bottom)
      expect(api().following).toBe(true)
    })

    it('gives the end back when something else takes the room', async () => {
      const { s, fold, open, api, resize } = await atTheEnd()
      high(fold, 20)
      await open(20)
      // The panel beside the chat: all text is narrower, and so higher, the fold's too.
      Object.defineProperty(s.el, 'offsetWidth', { configurable: true, value: 500 })
      high(fold, 40)
      act(() => {
        s.grow(117)
        resize.resized()
      })
      expect(s.top).toBe(s.bottom)
      expect(api()).toMatchObject({ following: true, showLatest: false })
      // Nor is the fold taken for one that grew when other content does.
      act(() => {
        s.grow(200)
        resize.resized()
      })
      expect(s.top).toBe(s.bottom)
      expect(api().following).toBe(true)
    })

    it('holds the view only until new text: then the end is kept as before', async () => {
      const { s, open, arrives, resize } = await atTheEnd()
      await open(20)
      arrives(1, 10)
      await frame()
      await frame()
      act(() => {
        s.grow(30)
        resize.resized()
      })
      expect(s.top).toBe(s.bottom)
    })

    it('counts Space as reading on, but not where it presses a button', async () => {
      for (const [tag, back] of [
        ['div', false],
        ['button', true],
      ] as const) {
        const { s, open, close, pressSpace, api } = await atTheEnd()
        const on = s.el.appendChild(document.createElement(tag))
        await open(600)
        pressSpace(on)
        await close(200)
        expect(api().following).toBe(back)
      }
    })

    it('takes the reader back to the end when that fold closes, also while text arrives', async () => {
      const { s, open, close, api, arrives } = await atTheEnd()
      await open(300)
      arrives(1, 120)
      await close(300)
      expect(api()).toMatchObject({ following: true, showLatest: false })
      expect(s.top).toBe(s.bottom)
      arrives(2, 50)
      expect(s.top).toBe(s.bottom)
    })

    it('goes back with the fold around it too, and not with another one', async () => {
      const { s, inner, open, close, api, arrives } = await atTheEnd()
      await open(300, inner)
      arrives(1, 200)
      const other = document.createElement('div')
      s.el.append(other)
      await close(0, other)
      expect(api().following).toBe(false)
      await close(300)
      expect(api().following).toBe(true)
    })

    it.each([
      ['the wheel', () => new WheelEvent('wheel', { deltaY: 40 })],
      ['a key', () => new KeyboardEvent('keydown', { key: 'PageDown' })],
      ['a finger', () => Object.assign(new Event('touchmove'), { touches: [{ clientY: 5 }] })],
      ['the scrollbar', () => new Event('pointerdown')],
    ])('leaves him where he is after %s', async (_, event) => {
      const { s, open, close, api } = await atTheEnd()
      await open(600)
      act(() => {
        s.el.dispatchEvent(event())
        s.userScroll(s.top + 100)
      })
      const before = s.top
      await close(200)
      expect(api().following).toBe(false)
      expect(s.top).toBe(before)
    })
  })

  it('holds the paragraph a paused reader is at when the turn above it folds', async () => {
    const s = fakeScroller()
    const rect = (top: number, height: number) => ({ top, bottom: top + height }) as DOMRect
    s.el.getBoundingClientRect = () => rect(0, 0)
    /** One turn: its work, then ten paragraphs of 100 each. */
    const lay = (status: string, work: number) => {
      const turn = document.createElement('article')
      turn.dataset.turnStatus = status
      turn.innerHTML = `<div class="chat-fold"></div><div class="chat-text"><div>${'<p></p>'.repeat(10)}</div></div>`
      turn.getBoundingClientRect = () => rect(-s.top, work + 1000)
      turn.querySelector('.chat-fold')!.getBoundingClientRect = () => rect(-s.top, work)
      turn.querySelectorAll('p').forEach((p, i) => {
        p.getBoundingClientRect = () => rect(work + i * 100 - s.top, 100)
      })
      s.el.replaceChildren(turn)
      s.setHeight(work + 1000)
      return turn
    }
    lay('live', 300)
    let api!: FollowScroll
    const draw = (version: number) => (
      <Harness el={s.el} version={version} onApi={(a) => (api = a)} />
    )
    const { rerender } = render(draw(0))
    await frame()
    act(() => s.userScroll(550))
    // The third paragraph is at the top, 50 of it gone.
    const done = lay('done', 40)
    const fold = done.querySelector<HTMLElement>('.chat-fold')!
    fold.dataset.fold = 'y'
    // It may not close slowly: the text would go up with it.
    expect(api.folds.closes(fold)).toBe(false)
    rerender(draw(0))
    expect(s.top).toBe(550 - 260)
    expect(api.following).toBe(false)
  })
})
