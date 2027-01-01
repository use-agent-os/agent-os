// What moves, and what must not wait for it: before the library has loaded, and with
// "reduce motion", everything is there at once and gone at once.
import '@/test/web'
import { act, render, screen, waitFor } from '@testing-library/react'
import { MotionGlobalConfig } from 'motion/react'
import { use, useRef, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { stubMatchMedia } from '@/test/web'
import { Mark } from './Mark'
import { MotionProvider } from './MotionProvider'
import { MotionContext, useEntrance } from './motion-state'
import { ENTRANCES } from './presets'
import { compare, Row, Rows, withLeaving } from './Rows'

/** What an entrance plays on an element; jsdom has no animations of its own. */
const played = vi.fn<(keyframes: unknown) => object>(() => ({ onfinish: null, cancel() {} }))
Object.defineProperty(HTMLElement.prototype, 'animate', { value: played, configurable: true })

const reduceMotion = (on: boolean) =>
  stubMatchMedia((query) => on && query.includes('prefers-reduced-motion'))

/** In the page once the library is there. */
const Ready = () => (use(MotionContext).loaded ? <i data-testid="ready" /> : null)

function List({ rows, quiet }: { rows: string[]; quiet?: string }) {
  return (
    <ul>
      <Rows quiet={quiet}>
        {rows.map((row) => (
          <Row key={row}>{row}</Row>
        ))}
      </Rows>
    </ul>
  )
}

function Page() {
  const main = useRef<HTMLElement>(null)
  useEntrance('page', main)
  return <main ref={main}>page</main>
}

function Everything({ rows = ['a', 'b', 'c'], open = false }: { rows?: string[]; open?: boolean }) {
  return (
    <>
      <Ready />
      <List rows={rows} />
      <Mark of="menu" className="mark" />
      {open ? <Page /> : null}
    </>
  )
}

const items = () => screen.queryAllByRole('listitem', { hidden: true }).map((li) => li.textContent)

/** Nothing on the way to an element hides it or holds it back. */
function there(el: HTMLElement) {
  for (let at: HTMLElement | null = el; at; at = at.parentElement) {
    expect(['', '1'], at.outerHTML.slice(0, 120)).toContain(at.style.opacity)
    expect(at.style.height).not.toBe('0px')
    expect(at.style.visibility).not.toBe('hidden')
    expect(at.style.transform || 'none').toBe('none')
  }
}

const wrap = (children: ReactNode) => <MotionProvider>{children}</MotionProvider>

beforeEach(() => {
  played.mockClear()
  reduceMotion(false)
})

/** What must hold while nothing moves, for either reason. */
async function everythingAtOnce(loaded: boolean) {
  const { rerender } = render(wrap(<Everything />))
  if (loaded) await screen.findByTestId('ready')
  else await act(async () => {})
  rerender(wrap(<Everything rows={['new', 'a', 'c']} open />))
  there(screen.getByText('new'))
  there(screen.getByText('page'))
  await waitFor(() => expect(items()).toEqual(['new', 'a', 'c']), { timeout: 100 })

  expect(played).not.toHaveBeenCalled()
  return { rerender }
}

describe('before the library has loaded', () => {
  // It never does: the same state as while it is on its way.
  beforeEach(() => {
    vi.doMock('./features', () => {
      throw new Error('offline')
    })
  })
  afterEach(() => {
    vi.doUnmock('./features')
  })

  it('shows what comes and drops what goes, at once', async () => {
    const { rerender } = await everythingAtOnce(false)
    expect(screen.queryByTestId('ready')).toBeNull()
    expect(document.querySelector('.mark')).toBeInTheDocument()
    rerender(wrap(<Everything rows={[]} />))
    expect(items()).toEqual([])
  })
})

describe('with "reduce motion"', () => {
  it('is instant, fades too', async () => {
    reduceMotion(true)
    await everythingAtOnce(true)
    expect(MotionGlobalConfig.skipAnimations).toBe(true)
  })
})

describe('once it has loaded', () => {
  async function start(ui: ReactNode) {
    const view = render(wrap(ui))
    await screen.findByTestId('ready')
    return view
  }

  it('lets a row leave: out of reach first, then gone', async () => {
    const ui = (rows: string[], quiet?: string) => (
      <>
        <Ready />
        <List rows={rows} quiet={quiet} />
      </>
    )
    const { rerender } = await start(ui(['a', 'b', 'c']))
    // The first rows are simply there.
    there(screen.getByText('a'))
    rerender(wrap(ui(['a', 'c'])))
    expect(items()).toEqual(['a', 'b', 'c'])
    expect(screen.getByText('b')).toHaveAttribute('inert')
    await waitFor(() => expect(items()).toEqual(['a', 'c']))
    // A new one starts from nothing.
    rerender(wrap(ui(['new', 'a', 'c'])))
    expect(screen.getByText('new').style.opacity).toBe('0')
    expect(screen.getByText('new').style.overflow).toBe('hidden')
    await waitFor(() => there(screen.getByText('new')))
    // Nor does it clip what it holds, a ring around the focus, until the list is drawn again.
    await waitFor(() => expect(screen.getByText('new').style.overflow).toBe(''))
    // A filter shows its result, not the way there.
    rerender(wrap(ui(['c', 'd'], 'typed')))
    there(screen.getByText('d'))
    await waitFor(() => expect(items()).toEqual(['c', 'd']), { timeout: 100 })
  })

  it('plays the entrance of a page once', async () => {
    const { rerender } = await start(<Ready />)
    rerender(wrap([<Ready key="r" />, <Page key="p" />]))
    rerender(wrap([<Ready key="r" />, <Page key="p" />]))
    // Its opacity, and nothing that moves it.
    expect(played.mock.calls).toEqual([[ENTRANCES.page.keyframes, expect.anything()]])
    // Nothing of it stays on the element, where it would keep a layer.
    const main = screen.getByText('page')
    act(() => (played.mock.results[0]!.value as { onfinish(): void }).onfinish())
    await waitFor(() => expect(main.style.opacity).toBe(''))
  })
})

describe('compare', () => {
  it('tells rows that passed others from rows that come and go', () => {
    const list = (before: string, after: string) => {
      const { passed, count } = compare([...before], [...after])
      return [passed.join(''), count]
    }
    expect(list('abc', 'ac')).toEqual(['', 1])
    expect(list('ab', 'nab')).toEqual(['', 1])
    expect(list('abcd', 'dabc')).toEqual(['d', 0])
    expect(list('abcd', 'bcda')).toEqual(['a', 0])
    expect(list('abc', 'bac')).toEqual(['b', 0])
    expect(list('abc', 'cna')).toEqual(['c', 2])
  })
})

describe('a list while a row leaves', () => {
  const list = (keys: string, leaving = '') =>
    [...keys].map((key) => ({ key, child: <i />, leaving: leaving.includes(key) }))
  const names = (rows: { key: string; leaving: boolean }[]) =>
    rows.map((row) => (row.leaving ? `(${row.key})` : row.key)).join('')

  it('keeps the row beside the neighbour it had', () => {
    expect(names(withLeaving(list('abc'), list('ac')))).toBe('a(b)c')
    // By its number it would be put back above "a", and slide across it.
    expect(names(withLeaving(list('abc'), list('nac')))).toBe('na(b)c')
    expect(names(withLeaving(list('abc'), list('nbc')))).toBe('n(a)bc')
    expect(names(withLeaving(list('abc', 'b'), list('a')))).toBe('a(b)(c)')
    expect(names(withLeaving(list('ab'), list('')))).toBe('(a)(b)')
  })

  it('shows neither when one goes while others change places', async () => {
    const ui = (rows: string[]) => wrap([<Ready key="r" />, <List key="l" rows={rows} />])
    const { rerender } = render(ui(['a', 'b', 'c', 'd']))
    await screen.findByTestId('ready')
    rerender(ui(['a', 'c', 'd']))
    expect(items()).toEqual(['a', 'b', 'c', 'd'])
    rerender(ui(['d', 'a', 'c']))
    expect(items()).toEqual(['d', 'a', 'c'])
    expect(played).not.toHaveBeenCalled()
  })
})

describe('rows that change places', () => {
  const many = Array.from({ length: 200 }, (_, i) => `row ${i}`)
  const row = (text: string) => screen.getByText(text)
  beforeEach(() => {
    // jsdom has no layout: each row is 40 high, under the one before, in a window of 400.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      const at = [...(this.parentElement?.children ?? [])].indexOf(this)
      return this.tagName === 'LI' ? new DOMRect(0, at * 40, 200, 40) : new DOMRect(0, 0, 200, 400)
    })
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        tell: (now: { isIntersecting: boolean }[]) => void
        constructor(tell: (now: { isIntersecting: boolean }[]) => void) {
          this.tell = tell
        }
        observe(el: HTMLElement) {
          this.tell([{ isIntersecting: el.getBoundingClientRect().top < 400 }])
        }
        disconnect() {}
      },
    )
  })
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('fade in where the others made room, and only those in sight glide', async () => {
    const ui = (rows: string[], quiet?: string) =>
      wrap([<Ready key="r" />, <List key="l" rows={rows} quiet={quiet} />])
    const { rerender } = render(ui(many))
    await screen.findByTestId('ready')
    await act(async () => {})
    rerender(ui(['row 199', ...many.slice(0, -1)]))
    expect(played.mock.calls.map(([keyframes]) => keyframes)).toEqual([ENTRANCES.row.keyframes])
    expect(played.mock.contexts).toEqual([row('row 199')])
    await waitFor(() => expect(row('row 3').style.transform).toMatch(/translate/))
    expect(row('row 9').style.transform).toMatch(/translate/)
    for (const there of ['row 199', 'row 20', 'row 150'])
      expect(row(there).style.transform || 'none').toBe('none')
    await waitFor(() => expect(row('row 3').style.transform).toBe('none'))

    // One in sight does not glide either, across the others.
    played.mockClear()
    const rows = ['row 5', 'row 199', ...many.slice(0, 5), ...many.slice(6, -1)]
    rerender(ui(rows))
    expect(played.mock.contexts).toEqual([row('row 5')])
    await waitFor(() => expect(row('row 3').style.transform).toMatch(/translate/))
    expect(row('row 5').style.transform || 'none').toBe('none')
    await waitFor(() => expect(row('row 3').style.transform).toBe('none'))

    // Nor later, when a filter shows its result at once.
    rerender(ui(['row 3', ...rows.filter((name) => name !== 'row 3')]))
    rerender(ui(['row 0', 'row 1', 'row 3', 'row 4'], 'typed'))
    await act(() => new Promise((done) => setTimeout(done, 50)))
    expect(row('row 3').style.transform || 'none').toBe('none')
    rerender(ui(rows))

    // More than a few at once are simply there.
    played.mockClear()
    rerender(ui([...rows.slice(0, 20).reverse(), ...rows.slice(20)]))
    await act(() => new Promise((done) => setTimeout(done, 50)))
    expect(played).not.toHaveBeenCalled()
    expect(row('row 3').style.transform).toBe('none')
  })
  it('spares the browser the rows out of sight, and not with "reduce motion"', async () => {
    const heard = new Set<() => void>()
    let reduced = false
    window.matchMedia = (media: string) =>
      ({
        get matches() {
          return reduced && media.includes('prefers-reduced-motion')
        },
        media,
        addEventListener: (_: string, fn: () => void) => heard.add(fn),
        removeEventListener: (_: string, fn: () => void) => heard.delete(fn),
      }) as unknown as MediaQueryList
    render(wrap([<Ready key="r" />, <List key="l" rows={many} />]))
    await screen.findByTestId('ready')
    await act(async () => {})
    expect(row('row 9')).not.toHaveAttribute('data-far')
    expect(row('row 10')).toHaveAttribute('data-far')
    // Switched on while the console is open: no row stays cut, its focus ring with it.
    act(() => {
      reduced = true
      heard.forEach((fn) => fn())
    })
    expect(document.querySelector('[data-far]')).toBeNull()
  })
})
