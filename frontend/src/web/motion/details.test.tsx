// What a `<details>` shows, and a part that is there only while it is open: they move by a
// press and by nothing else, and the browser keeps what it does with them.
import { act, fireEvent, render, screen } from '@testing-library/react'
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
beforeEach(() => {
  letThingsMove()
  whole = 200
  resized = []
  height.mockImplementation(function (this: HTMLElement) {
    return this.hidden ? 0 : parseFloat(this.style.height || `${whole}`)
  })
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(private told: () => void) {
        resized.push(told)
      }
      observe() {}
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
          <input aria-label="inside" />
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
    /** Where it begins on the screen, and how far its page is scrolled. */
    let rect: MockInstance<() => DOMRect>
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
      await act(async () => rerender(page(true)))
      const scroller = screen.getByTestId('page')
      scroller.scrollTop = 300
      /** The one above is this much lower now: all below it is higher on the screen. */
      const closes = (by: number) => {
        top(400 - by)
        act(() => resized.forEach((told) => told()))
      }
      return { scroller, closes }
    }
    afterEach(() => rect.mockRestore())

    it('begins where it was pressed: the page scrolls by what is gone', async () => {
      const { scroller, closes } = await opens()
      closes(60)
      expect(scroller.scrollTop).toBe(240)
      // The browser keeps nothing else in place meanwhile, and does again after it.
      expect(scroller.style.overflowAnchor).toBe('none')
      await arrive()
      expect(scroller.style.overflowAnchor).toBe('')
      closes(60)
      expect(scroller.scrollTop).toBe(240)
    })

    it.each(['wheel', 'touchmove', 'keydown', 'pointerdown'])('lets go at a %s', async (what) => {
      const { scroller, closes } = await opens()
      fireEvent(scroller, new Event(what))
      closes(60)
      expect(scroller.scrollTop).toBe(300)
      expect(scroller.style.overflowAnchor).toBe('')
    })
  })
})
