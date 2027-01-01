// A fold opens and closes from where it is seen, and what waits for an answer stops all
// that moves around it.
import { act, render, screen } from '@testing-library/react'
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { finishAll, letThingsMove, moves, withMotion } from '@/test/web-motion'
import { Fold } from './Fold'
import { ReaderContext } from './motion-state'
import { Row, Rows } from './Rows'
import { Steady, useSteady } from './Steady'

/** How high a part is drawn: jsdom has no layout. */
const height = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get')
afterAll(() => height.mockRestore())
beforeEach(() => {
  letThingsMove()
  height.mockImplementation(function (this: HTMLElement) {
    return this.hidden ? 0 : parseFloat(this.style.height || '200')
  })
})
afterEach(() => vi.doUnmock('./features'))

const Request = () => {
  useSteady(true)
  return <p>Allow?</p>
}
interface Props {
  open: boolean
  was?: boolean
  asks?: boolean
  rows?: string[]
  /** The fold is not there yet. */
  none?: boolean
}
const ui = ({ open, was, asks = false, rows = [], none }: Props) =>
  withMotion(
    <Steady>
      {none ? null : (
        <Fold open={open} was={was}>
          <b>work</b>
        </Fold>
      )}
      <ul>
        <Rows>
          {rows.map((row) => (
            <Row key={row}>{row}</Row>
          ))}
        </Rows>
      </ul>
      {asks ? <Request /> : null}
    </Steady>,
  )
async function start(props: Props) {
  const view = render(ui(props))
  await screen.findByTestId('motion-ready')
  return (next: Props) => act(async () => view.rerender(ui(next)))
}
const fold = () => screen.getByText('work').parentElement!

describe('a fold', () => {
  it('is drawn with its first opening, and opens to its whole height', async () => {
    const draw = await start({ open: false })
    expect(screen.queryByText('work')).toBeNull()
    await draw({ open: true })
    expect(fold().hidden).toBe(false)
    expect(moves()).toEqual(['height 0px>200px', 'opacity 0>1'])
    await act(async () => finishAll())
    // Nothing is left on it: what comes into it later has its room.
    expect(fold().getAttribute('style') || '').toBe('')
  })

  it('closes, out of reach from the start, and stays drawn', async () => {
    const draw = await start({ open: false })
    await draw({ open: true })
    await act(async () => finishAll())
    await draw({ open: false })
    expect(moves()[0]).toBe('height 200px>0px')
    expect(fold().inert).toBe(true)
    expect(fold().hidden).toBe(false)
    await act(async () => finishAll())
    expect(fold().hidden).toBe(true)
  })

  it('turns back from where it is seen', async () => {
    const draw = await start({ open: false })
    await draw({ open: true })
    fold().style.height = '80px'
    fold().style.opacity = '0.5'
    await draw({ open: false })
    expect(moves()).toEqual(['height 80px>0px', 'opacity 0.5>0'])
    expect(fold().inert).toBe(true)
  })

  it('folds away what was shown in its place before it was there', async () => {
    const draw = await start({ open: false, none: true })
    await draw({ open: false, was: true })
    expect(moves()[0]).toBe('height 200px>0px')
    expect(fold().hidden).toBe(false)
  })

  it('asks the reader’s place first, and tells it at the end', async () => {
    const reader = { opens: vi.fn(), closes: vi.fn(() => false), closed: vi.fn() }
    const draw = (open: boolean) =>
      withMotion(
        <ReaderContext value={reader}>
          <Fold open={open}>
            <b>work</b>
          </Fold>
        </ReaderContext>,
      )
    const { rerender } = render(draw(false))
    await screen.findByTestId('motion-ready')
    reader.opens.mockImplementation((part: HTMLElement) => expect(part.offsetHeight).toBe(200))
    rerender(draw(true))
    expect(reader.opens).toHaveBeenCalledWith(fold())
    await act(async () => finishAll())
    rerender(draw(false))
    expect(moves()).toEqual([])
    expect(fold().hidden).toBe(true)
    expect(reader.closed).toHaveBeenCalledWith(fold())
  })
})

describe('at once', () => {
  async function both(draw: (next: Props) => Promise<unknown>) {
    await draw({ open: true })
    expect(fold().hidden).toBe(false)
    await draw({ open: false })
    expect(fold().hidden).toBe(true)
    expect(moves()).toEqual([])
  }

  it('with "reduce motion"', async () => {
    letThingsMove(true)
    await both(await start({ open: false }))
  })

  it('before the library has loaded', async () => {
    vi.doMock('./features', () => {
      throw new Error('offline')
    })
    const view = render(ui({ open: false }))
    await act(async () => {})
    expect(screen.queryByTestId('motion-ready')).toBeNull()
    await both((next) => act(async () => view.rerender(ui(next))))
  })

  it('while a request waits', async () => {
    const draw = await start({ open: false, asks: true })
    await both((next) => draw({ ...next, asks: true }))
  })
})

describe('a request that comes while something moves', () => {
  it('finds the fold open', async () => {
    const draw = await start({ open: false })
    await draw({ open: true })
    expect(moves()).toHaveLength(2)
    await draw({ open: true, asks: true })
    expect(moves()).toEqual([])
    expect(fold().getAttribute('style') || '').toBe('')
  })

  it('finds the fold closed', async () => {
    const draw = await start({ open: false })
    await draw({ open: true })
    await act(async () => finishAll())
    await draw({ open: false })
    await draw({ open: false, asks: true })
    expect(fold().hidden).toBe(true)
  })

  it('finds no row on its way out, and the new one in its place', async () => {
    const draw = await start({ open: false, rows: ['a', 'b'] })
    const items = () => screen.getAllByRole('listitem', { hidden: true })
    await draw({ open: false, rows: ['b', 'c'] })
    expect(items().map((li) => li.textContent)).toEqual(['a', 'b', 'c'])
    expect(items()[2]!.style.overflow).toBe('hidden')
    await draw({ open: false, rows: ['b', 'c'], asks: true })
    expect(items().map((li) => li.textContent)).toEqual(['b', 'c'])
    await vi.waitFor(() => expect(items()[1]!.style.height).toBe('auto'), { timeout: 100 })
    expect(items()[1]!.style.opacity).toBe('1')
  })
})
