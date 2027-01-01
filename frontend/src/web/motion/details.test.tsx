// What a `<details>` shows, and a part that is there only while it is open: they move by a
// press and by nothing else, and the browser keeps what it does with them.
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { useLayoutEffect, useRef } from 'react'
import {
  afterAll,
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
  type MockInstance,
} from 'vitest'
import { finishAll, letThingsMove, moves, withMotion } from '@/test/web-motion'
import { DetailsBody } from './Details'
import { Unfold } from './Fold'
import { Steady } from './Steady'

/** How high a part is drawn: jsdom has no layout. */
let whole = 200
const height = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get')
afterAll(() => height.mockRestore())
/** Tells the page of a new size, as a browser does before it paints. */
let resized: (() => void)[] = []
let watched: Element[] = []
beforeEach(() => {
  letThingsMove()
  whole = 200
  resized = []
  watched = []
  height.mockImplementation(function (this: HTMLElement) {
    return this.hidden ? 0 : parseFloat(this.style.height || `${whole}`)
  })
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(private told: () => void) {}
      observe(el: Element) {
        watched.push(el)
        if (!resized.includes(this.told)) resized.push(this.told)
      }
      disconnect() {
        resized = resized.filter((told) => told !== this.told)
      }
    },
  )
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.doUnmock('./features')
})
const ready = () => screen.findByTestId('motion-ready')
const arrive = () => act(async () => finishAll())

describe('the body of a <details>', () => {
  const ui = (still = false, open?: boolean) =>
    withMotion(
      <Steady still={still}>
        <details open={open}>
          <summary>More</summary>
          <DetailsBody>
            <input aria-label="inside" />
          </DetailsBody>
        </details>
      </Steady>,
    )
  const details = () => document.querySelector('details')!
  const body = () => document.querySelector<HTMLElement>('details > .flow-root')!
  const press = () => act(async () => void fireEvent.click(screen.getByText('More')))

  it('opens to its whole height by a press, and nothing is left on it', async () => {
    render(ui())
    await ready()
    await press()
    expect(details().open).toBe(true)
    expect(moves()).toEqual(['height 0px>200px', 'opacity 0>1'])
    await arrive()
    expect(body().getAttribute('style') || '').toBe('')
  })

  it('is closed from the start, and its content goes out of sight behind that', async () => {
    render(ui())
    await ready()
    await press()
    await arrive()
    await press()
    expect(details().open).toBe(false)
    expect(moves()[0]).toBe('height 200px>0px')
    expect(details()).toHaveAttribute('data-leaves')
    expect(body().inert).toBe(true)
    await arrive()
    expect(details()).not.toHaveAttribute('data-leaves')
    expect(body().inert).toBe(false)
    // Never hidden by us: a search in the page finds it and opens it.
    expect(body().hidden).toBe(false)
  })

  it('turns back from where it is seen', async () => {
    render(ui())
    await ready()
    await press()
    body().style.height = '80px'
    body().style.opacity = '0.5'
    await press()
    expect(moves()).toEqual(['height 80px>0px', 'opacity 0.5>0'])
    body().style.height = '30px'
    await press()
    expect(moves()[0]).toBe('height 30px>200px')
    expect(details()).not.toHaveAttribute('data-leaves')
    expect(body().inert).toBe(false)
  })

  it('is there at once when something else opens it: a search, the page', async () => {
    const { rerender } = render(ui())
    await ready()
    await act(async () => void (details().open = true))
    expect(moves()).toEqual([])
    await act(async () => void (details().open = false))
    rerender(ui(false, true))
    await act(async () => {})
    expect(details().open).toBe(true)
    expect(moves()).toEqual([])
  })

  it('does not count a press that something else has used', async () => {
    render(ui())
    await ready()
    const summary = screen.getByText('More')
    summary.addEventListener('click', (event) => event.preventDefault(), { once: true })
    await press()
    expect(details().open).toBe(false)
    // A moment later something else opens it.
    await act(() => new Promise((next) => setTimeout(next, 5)))
    await act(async () => void (details().open = true))
    expect(moves()).toEqual([])
  })

  it('is at once with "reduce motion", under a request, and without the library', async () => {
    const both = async () => {
      await press()
      expect(details().open).toBe(true)
      await press()
      expect(details().open).toBe(false)
      expect(details()).not.toHaveAttribute('data-leaves')
      expect(moves()).toEqual([])
    }
    const still = render(ui(true))
    await ready()
    await both()
    still.unmount()
    letThingsMove(true)
    const reduced = render(ui())
    await ready()
    await both()
    reduced.unmount()
    letThingsMove()
    vi.doMock('./features', () => {
      throw new Error('offline')
    })
    render(ui())
    await act(async () => {})
    await both()
  })

  it('has arrived when a request comes', async () => {
    const { rerender } = render(ui())
    await ready()
    await press()
    await arrive()
    await press()
    await act(async () => rerender(ui(true)))
    expect(moves()).toEqual([])
    expect(details()).not.toHaveAttribute('data-leaves')
  })
})

describe('a part that is there only while it is open', () => {
  const ui = (open: boolean, still = false) =>
    withMotion(
      <Steady still={still}>
        <Unfold open={open} around={(fold) => <section>{fold}</section>}>
          <input aria-label="inside" autoFocus />
        </Unfold>
      </Steady>,
    )
  const input = () => screen.queryByRole('textbox', { hidden: true })
  const draw = async (first = false) => {
    const { rerender } = render(ui(first))
    await ready()
    return (...next: Parameters<typeof ui>) => act(async () => rerender(ui(...next)))
  }

  it('comes with its opening, goes when it is closed, and begins anew', async () => {
    const then = await draw()
    expect(document.querySelector('section')).toBeNull()
    await then(true)
    expect(moves()).toEqual(['height 0px>200px', 'opacity 0>1'])
    fireEvent.change(input()!, { target: { value: 'typed' } })
    await arrive()
    await then(false)
    expect(input()).not.toBeNull()
    await arrive()
    expect(document.querySelector('section')).toBeNull()
    await then(true)
    expect(input()).toHaveValue('')
    expect(moves()[0]).toBe('height 0px>200px')
  })

  it('comes in sight, so that a field in it can take the focus', async () => {
    const hidden: unknown[] = []
    /** When `autoFocus` asks for it: as it comes into the page, and not later. */
    const Field = () => {
      const own = useRef<HTMLInputElement>(null)
      useLayoutEffect(() => void hidden.push(own.current!.closest('[hidden]')), [])
      return <input ref={own} />
    }
    const field = (open: boolean) =>
      withMotion(
        <Unfold open={open}>
          <Field />
        </Unfold>,
      )
    const { rerender } = render(field(false))
    await ready()
    await act(async () => rerender(field(true)))
    expect(hidden).toEqual([null])
    expect(moves()[0]).toBe('height 0px>200px')
  })

  it('begins anew and in reach also when it still closes, and turns back from there', async () => {
    const then = await draw()
    await then(true)
    await arrive()
    fireEvent.change(input()!, { target: { value: 'typed' } })
    await then(false)
    const fold = document.querySelector<HTMLElement>('[data-fold]')!
    fold.style.height = '80px'
    const reach: boolean[] = []
    const watch = vi.spyOn(HTMLElement.prototype, 'focus').mockImplementation(function (
      this: HTMLElement,
    ) {
      reach.push(!fold.inert)
    })
    await then(true)
    watch.mockRestore()
    expect(input()).toHaveValue('')
    expect(reach).toEqual([true])
    expect(document.querySelector('[data-fold]')).toBe(fold)
    expect(moves()[0]).toBe('height 80px>200px')
  })

  it('is simply there when it is open from the start, and gone at once under a request', async () => {
    const then = await draw(true)
    expect(input()).not.toBeNull()
    expect(moves()).toEqual([])
    await then(false, true)
    expect(input()).toBeNull()
    // The next time it is opened by a press, as any other.
    await then(false)
    await then(true)
    expect(moves()[0]).toBe('height 0px>200px')
  })

  it('makes room at the same pace for what it loads', async () => {
    const then = await draw()
    await then(true)
    await arrive()
    whole = 340
    act(() => resized.forEach((told) => told()))
    expect(moves()[0]).toBe('height 200px>340px')
    await arrive()
    expect(document.querySelector('[data-fold]')!.getAttribute('style') || '').toBe('')
  })

  it('goes on from where it is when that comes while it still opens', async () => {
    const then = await draw()
    await then(true)
    const fold = document.querySelector<HTMLElement>('[data-fold]')!
    fold.style.height = '90px'
    fold.style.opacity = '0.4'
    const inner = fold.firstElementChild as HTMLElement
    height.mockImplementation(function (this: HTMLElement) {
      return this === inner ? 340 : parseFloat(this.style.height || '340')
    })
    act(() => resized.forEach((told) => told()))
    expect(moves()).toEqual(['height 90px>340px', 'opacity 0.4>1'])
  })

  it('does not grow while it closes', async () => {
    const then = await draw()
    await then(true)
    await arrive()
    await then(false)
    const before = moves()
    whole = 340
    act(() => resized.forEach((told) => told()))
    expect(moves()).toEqual(before)
  })

  describe('opened while one above it closes', () => {
    let rect: MockInstance<() => DOMRect>
    /** A page of 1000 that shows 400 of it, scrolled to 300, with the part opened at 400. */
    async function opens() {
      rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      const top = (at: number) => rect.mockReturnValue({ top: at } as DOMRect)
      top(400)
      const page = (open: boolean) => (
        <div data-testid="page" style={{ overflowY: 'auto' }}>
          {ui(open)}
        </div>
      )
      const { rerender } = render(page(false))
      await ready()
      const scroller = screen.getByTestId('page')
      let long = 1000
      Object.defineProperties(scroller, {
        scrollHeight: { get: () => long },
        clientHeight: { get: () => 400 },
      })
      scroller.scrollTop = 300
      await act(async () => rerender(page(true)))
      const tell = () => act(() => resized.forEach((told) => told()))
      return {
        scroller,
        /** The one above is this much lower now: all below it is higher on the screen. */
        closes(by: number) {
          top(400 - by)
          tell()
        },
        /** The browser has scrolled it there, and says so or not yet. */
        scrolls(to: number, says = true) {
          scroller.scrollTop = to
          if (says) fireEvent.scroll(scroller)
        },
        shorter: (by: number) => (long -= by),
        /** What it loaded is this much higher. */
        loads(by: number) {
          whole += by
          tell()
        },
      }
    }
    afterEach(() => rect.mockRestore())

    it('begins where it was pressed: the page scrolls by what is gone', async () => {
      const { scroller, closes } = await opens()
      closes(60)
      expect(scroller.scrollTop).toBe(240)
      // Its own scroll, which the browser tells as any other.
      fireEvent.scroll(scroller)
      closes(60)
      expect(scroller.scrollTop).toBe(180)
      // The browser keeps nothing else in place meanwhile, and does again after it.
      expect(scroller.style.overflowAnchor).toBe('none')
      await arrive()
      expect(scroller.style.overflowAnchor).toBe('')
      closes(60)
      expect(scroller.scrollTop).toBe(180)
    })

    it('is told of what closes above it before it has a height itself', async () => {
      await opens()
      // What the page scrolls gets shorter by it.
      expect(watched).toContain(document.querySelector('[data-testid="page"] > section'))
      expect(watched).toContain(document.querySelector('[data-fold]'))
    })

    it.each([
      ['as soon as the browser says so', true],
      ['in the next frame, when it has not said so yet', false],
    ])('lets go when the reader scrolls, %s', async (_, says) => {
      const { scroller, closes, scrolls } = await opens()
      scrolls(260, says)
      closes(60)
      expect(scroller.scrollTop).toBe(260)
      expect(scroller.style.overflowAnchor).toBe('')
      // For good, also when the page comes back to where it was.
      scrolls(300)
      closes(90)
      expect(scroller.scrollTop).toBe(300)
    })

    it('does not take a rounded position for a scroll, nor a page that gets shorter', async () => {
      const { scroller, closes, scrolls, shorter } = await opens()
      scrolls(300.8)
      closes(60)
      expect(scroller.scrollTop).toBeCloseTo(240.8)
      shorter(400)
      scrolls(200)
      closes(50)
      expect(scroller.scrollTop).toBe(150)
    })

    it('begins there as well when it loads something, until the reader has scrolled', async () => {
      const { scroller, closes, scrolls, loads } = await opens()
      await arrive()
      loads(140)
      expect(moves()[0]).toBe('height 200px>340px')
      closes(20)
      expect(scroller.scrollTop).toBe(280)
      await arrive()
      // Away, and back to the very place: what they read is theirs now.
      scrolls(500)
      scrolls(280)
      // Its height at once, and nothing but the browser moves the page.
      loads(100)
      expect(moves()).toEqual([])
      closes(70)
      expect(scroller.scrollTop).toBe(280)
      expect(scroller.style.overflowAnchor).toBe('')
    })

    it('sees that the reader has scrolled when it loads something, told or not', async () => {
      const { scroller, scrolls, loads } = await opens()
      await arrive()
      scrolls(350, false)
      loads(140)
      expect(scroller.scrollTop).toBe(350)
      expect(moves()).toEqual([])
    })

    it('takes back what the browser did for what it loaded', async () => {
      const { scroller, scrolls, loads } = await opens()
      await arrive()
      // It kept what is below the part in its place.
      scrolls(440, false)
      loads(140)
      expect(scroller.scrollTop).toBe(300)
      expect(moves()).not.toEqual([])
    })

    it('gives the page back when it is taken away while it moves', async () => {
      const { scroller } = await opens()
      expect(scroller.style.overflowAnchor).toBe('none')
      cleanup()
      expect(scroller.style.overflowAnchor).toBe('')
    })

    it('leaves the page alone that another part holds', async () => {
      const { scroller } = await opens()
      await arrive()
      scroller.style.overflowAnchor = 'none'
      cleanup()
      expect(scroller.style.overflowAnchor).toBe('none')
    })
  })

  describe('two of them on one page', () => {
    let rect: MockInstance<() => DOMRect>
    afterEach(() => rect.mockRestore())
    /** Both begin at 400 on a page scrolled to 300; the one at `first` was just opened. */
    async function two(first: 0 | 1, still = false) {
      rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      rect.mockReturnValue({ top: 400 } as DOMRect)
      const page = (upper: boolean, lower: boolean) =>
        withMotion(
          <Steady still={still}>
            <div data-testid="page" style={{ overflowY: 'auto' }}>
              <Unfold open={upper}>upper</Unfold>
              <Unfold open={lower}>lower</Unfold>
            </div>
          </Steady>,
        )
      const { rerender, unmount } = render(page(false, false))
      await ready()
      const scroller = screen.getByTestId('page')
      Object.defineProperties(scroller, {
        scrollHeight: { get: () => 1000 },
        clientHeight: { get: () => 400 },
      })
      scroller.scrollTop = 300
      const draw = (upper: boolean, lower: boolean) => act(async () => rerender(page(upper, lower)))
      await draw(first === 0, first === 1)
      return {
        ...{ scroller, unmount, draw },
        /** In one drawing: the other is opened, and the first closes. */
        next: () => draw(first === 1, first === 0),
        gone: (by: number) => rect.mockReturnValue({ top: 400 - by } as DOMRect),
        tell: () => act(() => resized.forEach((told) => told())),
      }
    }

    it.each([
      ['above', 1],
      ['below', 0],
    ] as const)('the one pressed last, %s the other, has the page', async (_, first) => {
      const { scroller, next, gone, tell } = await two(first)
      await next()
      expect(scroller.style.overflowAnchor).toBe('none')
      gone(60)
      tell()
      expect(scroller.scrollTop).toBe(240)
      expect(scroller.style.overflowAnchor).toBe('none')
      await arrive()
      expect(scroller.style.overflowAnchor).toBe('')
    })

    it.each([
      ['above', 1],
      ['below', 0],
    ] as const)('finds the page in its place, %s', async (_, first) => {
      const { scroller, next, gone, tell } = await two(first)
      // What closes above went on since the last frame, and nobody was told yet.
      gone(50)
      await next()
      expect(scroller.scrollTop).toBe(250)
      tell()
      expect(scroller.scrollTop).toBe(250)
    })

    it('leaves nothing on the page: a scroll, the page that goes, a request', async () => {
      const scrolled = await two(1)
      await scrolled.next()
      scrolled.scroller.scrollTop = 200
      fireEvent.scroll(scrolled.scroller)
      expect(scrolled.scroller.style.overflowAnchor).toBe('')
      await arrive()
      expect(scrolled.scroller.style.overflowAnchor).toBe('')
      scrolled.unmount()
      rect.mockRestore()
      const left = await two(1)
      await left.next()
      left.unmount()
      expect(left.scroller.style.overflowAnchor).toBe('')
      rect.mockRestore()
      const still = await two(1, true)
      await still.next()
      expect(still.scroller.style.overflowAnchor).toBe('')
    })

    it('does not give it back to the first for what that loads later', async () => {
      const { scroller, draw, gone, tell } = await two(1)
      await draw(true, true)
      await arrive()
      const before = scroller.scrollTop
      // Both load. Only the last one pressed makes its room bit by bit.
      whole = 340
      tell()
      expect(moves().filter((one) => one.startsWith('height'))).toHaveLength(1)
      gone(30)
      tell()
      expect(scroller.scrollTop).toBe(before - 30)
    })

    it('holds nothing any more while it closes', async () => {
      const { scroller, draw, gone, tell } = await two(1)
      await draw(false, false)
      expect(scroller.style.overflowAnchor).toBe('')
      gone(60)
      tell()
      expect(scroller.scrollTop).toBe(300)
    })
  })

  it('keeps its content while it closes', async () => {
    const then = await draw()
    await then(true)
    await arrive()
    fireEvent.change(input()!, { target: { value: 'typed' } })
    await then(false)
    expect(input()).toHaveValue('typed')
  })

  it('takes text that wraps in a narrower window for no news', async () => {
    const wide = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(600)
    const then = await draw()
    await then(true)
    await arrive()
    whole = 260
    wide.mockReturnValue(400)
    act(() => resized.forEach((told) => told()))
    expect(moves()).toEqual([])
    // And what comes after that is news again.
    whole = 300
    act(() => resized.forEach((told) => told()))
    expect(moves()[0]).toBe('height 260px>300px')
    wide.mockRestore()
  })

  it('has what it loads at once when nobody opened it', async () => {
    await draw(true)
    whole = 340
    act(() => resized.forEach((told) => told()))
    expect(moves()).toEqual([])
  })
})
