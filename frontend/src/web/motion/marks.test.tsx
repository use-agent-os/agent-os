// The mark of a menu: one to a menu, on the current item, gliding there from the last
// one and from nowhere else. What is drawn is measured here by `boxes`, as jsdom lays
// nothing out.
import { stubMatchMedia } from '@/test/web'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MotionGlobalConfig } from 'motion/react'
import { readFileSync } from 'node:fs'
import { use, useState, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderRoutes } from '@/test/render-web'
import { resetShellState, sessionRow, shellRpc } from '@/test/web-shell'
import { webRouteChildren } from '@/web/app/routes'
import { SegmentedControl } from '@/web/components/ui/segmented-control'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/web/components/ui/tabs'
import { Shell } from '@/web/shell/Shell'
import { Marks } from './Mark'
import { MotionProvider } from './MotionProvider'
import { MotionContext } from './motion-state'

type Box = { x: number; y: number; width: number }
/** Items by what they say, in their menu; and menus by their name, in the window. */
let boxes: Record<string, Box>

function boxOf(el: Element): Box {
  const menu = el.closest('[data-marks]')
  const at = boxes[menu?.getAttribute('aria-label') ?? ''] ?? { x: 0, y: 0, width: 500 }
  if (!menu || el === menu) return at
  const item = el.classList.contains('menu-mark') ? el.parentElement! : el
  const box = boxes[item.textContent ?? ''] ?? { x: 0, y: 0, width: 0 }
  return { ...box, x: at.x + box.x, y: at.y + box.y }
}

beforeEach(() => {
  resetShellState()
  // The clock of the library stands, so what is on its way is where it starts from.
  MotionGlobalConfig.useManualTiming = true
  HTMLElement.prototype.animate ??= () => ({ cancel() {} }) as unknown as Animation
  // The setup of the tests asks for reduced motion.
  stubMatchMedia(() => false)
  boxes = {
    Day: { x: 10, y: 0, width: 50 },
    Week: { x: 110, y: 0, width: 50 },
    Month: { x: 210, y: 0, width: 50 },
  }
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    const { x, y, width } = boxOf(this)
    return new DOMRect(x, y, width, 20)
  })
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.doUnmock('./features')
})

/** In the page once the library is there. */
const Ready = () => (use(MotionContext).loaded ? <i data-testid="ready" /> : null)

const OPTIONS = ['Day', 'Week', 'Month'].map((value) => ({ value, label: value }))

function Range({ name, options = OPTIONS }: { name: string; options?: typeof OPTIONS }) {
  const [value, setValue] = useState('Day')
  return (
    <SegmentedControl
      aria-label={name}
      kind="toggle"
      value={value}
      onChange={setValue}
      options={options}
    />
  )
}

function Tabbed() {
  const [tab, setTab] = useState('day')
  return (
    <Tabs value={tab} onValueChange={setTab}>
      <TabsList aria-label="Tabs">
        <TabsTrigger value="day">Day</TabsTrigger>
        <TabsTrigger value="week">Week</TabsTrigger>
      </TabsList>
      <TabsContent value="day">Today</TabsContent>
      <TabsContent value="week">Seven days</TabsContent>
    </Tabs>
  )
}

const ui = (children: ReactNode) => (
  <MotionProvider>
    <Ready />
    {children}
  </MotionProvider>
)

async function start(children: ReactNode) {
  const view = render(ui(children))
  await screen.findByTestId('ready')
  return { ...view, redraw: (next: ReactNode) => view.rerender(ui(next)) }
}

/** The one mark in `menu`. */
function mark(menu: HTMLElement): HTMLElement {
  const all = menu.querySelectorAll<HTMLElement>('.menu-mark')
  expect(all).toHaveLength(1)
  return all[0]!
}
/** How far from its place a mark is drawn, in pixels; null where it just stands there. */
function away(el: HTMLElement): { x: number; y: number } | null {
  const at = /translate3d\((-?[\d.]+)px, (-?[\d.]+)px/.exec(el.style.transform)
  return at && { x: Number(at[1]), y: Number(at[2]) }
}
/** Lets what is on its way arrive. */
async function arrive(el: HTMLElement) {
  MotionGlobalConfig.useManualTiming = false
  await waitFor(() => expect(el.style.transform).toBe('none'))
  MotionGlobalConfig.useManualTiming = true
}
const group = (name: string) => screen.getByRole('group', { name })
/** Presses, and lets the library measure. */
async function press(el: HTMLElement) {
  await act(async () => {
    fireEvent.mouseDown(el)
    fireEvent.click(el)
  })
}
const pick = (menu: string, item: string) =>
  press(within(group(menu)).getByRole('button', { name: item }))

describe('a mark', () => {
  it('glides from the last item to the current one, and then stands there', async () => {
    await start(<Range name="Range" />)
    expect(away(mark(group('Range')))).toBeNull()
    await pick('Range', 'Week')
    const now = mark(group('Range'))
    expect(now.parentElement).toHaveTextContent('Week')
    expect(away(now)).toEqual({ x: -100, y: 0 })
    await arrive(now)
  })

  it('glides in a tab list too, where the tab and its panel are what they were', async () => {
    await start(<Tabbed />)
    const list = screen.getByRole('tablist', { name: 'Tabs' })
    expect(mark(list).parentElement).toBe(screen.getByRole('tab', { name: 'Day' }))
    await press(screen.getByRole('tab', { name: 'Week' }))
    const tab = screen.getByRole('tab', { name: 'Week', selected: true })
    expect(mark(list).parentElement).toBe(tab)
    expect(away(mark(list))).toEqual({ x: -100, y: 0 })
    expect(screen.getByRole('tabpanel', { name: 'Week' })).toHaveTextContent('Seven days')
  })

  it('belongs to one menu: of two on a page, the other one stays where it is', async () => {
    boxes.Second = { x: 0, y: 300, width: 500 }
    await start([<Range key="1" name="First" />, <Range key="2" name="Second" />])
    await pick('First', 'Month')
    expect(away(mark(group('First')))).toEqual({ x: -200, y: 0 })
    expect(away(mark(group('Second')))).toBeNull()
    await arrive(mark(group('First')))
    await pick('Second', 'Week')
    // From its own last item, not from the mark above it.
    expect(away(mark(group('Second')))).toEqual({ x: -100, y: 0 })
  })

  it('does not come from a menu that was closed', async () => {
    const { redraw } = await start(<Range key="1" name="Range" />)
    await pick('Range', 'Month')
    redraw(null)
    redraw(<Range key="2" name="Range" />)
    await act(async () => {})
    expect(mark(group('Range')).parentElement).toHaveTextContent('Day')
    expect(away(mark(group('Range')))).toBeNull()
  })

  it('stands on its item when a label grows', async () => {
    const { redraw } = await start(<Range name="Range" />)
    await pick('Range', 'Week')
    await arrive(mark(group('Range')))
    // A count in the label before it, and one in its own.
    boxes['Day 12'] = { x: 10, y: 0, width: 80 }
    boxes['Week 7'] = { x: 140, y: 0, width: 70 }
    const counted = [
      { value: 'Day', label: 'Day 12' },
      { value: 'Week', label: 'Week 7' },
    ]
    redraw(<Range name="Range" options={counted} />)
    await act(async () => {})
    expect(mark(group('Range')).parentElement).toHaveTextContent('Week 7')
    expect(mark(group('Range')).style.transform).toBe('none')
  })

  it('goes by its place in the menu when the page scrolls with the change', async () => {
    await start(<Range name="Range" />)
    const last = mark(group('Range'))
    const measure = vi.mocked(Element.prototype.getBoundingClientRect)
    const unscrolled = measure.getMockImplementation()!
    // The page is shorter with the other choice: it is scrolled back once the last mark
    // is gone, and the new one is measured 300 pixels further down.
    measure.mockImplementation(function (this: Element) {
      boxes.Range = { x: 0, y: last.isConnected ? 100 : 400, width: 500 }
      return unscrolled.call(this)
    })
    await pick('Range', 'Week')
    expect(boxes.Range!.y).toBe(400)
    expect(away(mark(group('Range')))).toEqual({ x: -100, y: 0 })
  })

  it('keeps its corners round on its way between items of different widths', async () => {
    boxes.Week!.width = 200
    await start(<Range name="Range" />)
    expect(mark(group('Range')).style.borderRadius).toBe('9999px')
    await pick('Range', 'Week')
    const now = mark(group('Range'))
    expect(now.style.transform).toContain('scale(0.25, 1)')
    // As a share of the box it is drawn as, which undoes the scale: 9999 of 50 by 20.
    expect(now.style.borderTopLeftRadius).toBe('19998% 49995%')
  })
})

describe('what a mark is drawn behind', () => {
  const css = readFileSync('src/web/styles/base.css', 'utf8')
  const rule = (selector: string) => {
    const at = css.indexOf(`\n  ${selector} {`)
    expect(at, selector).toBeGreaterThan(0)
    return css.slice(at, css.indexOf('}', at))
  }

  it('is all of its menu, and only that', () => {
    expect(rule('[data-marks]')).toContain('isolation: isolate;')
    expect(rule('.menu-mark')).toContain('z-index: -1;')
    expect(rule('.menu-mark')).toContain('position: absolute;')
  })

  it('has its place in the item: one in a tab list is positioned', async () => {
    await start(<Tabbed />)
    for (const tab of screen.getAllByRole('tab')) expect(tab).toHaveClass('relative')
  })

  it('is no item that is pressed: in a menu with a mark nothing shrinks', async () => {
    const shrinks = /\n  (\.press:active\S*(?: [^{]+)?) \{\s*scale: 0/.exec(css)![1]!
    const pressed = (el: Element) => el.matches(shrinks.replace(':active', ''))
    await start(
      <>
        <button className="press">Alone</button>
        <Marks>
          <div>
            <button className="press">Chip</button>
          </div>
        </Marks>
      </>,
    )
    expect(pressed(screen.getByText('Alone'))).toBe(true)
    expect(pressed(screen.getByText('Chip'))).toBe(false)
  })
})

describe('a mark that is simply there', () => {
  const settled = async () => {
    await pick('Range', 'Week')
    const now = mark(group('Range'))
    expect(now.parentElement).toHaveTextContent('Week')
    expect(now.style.transform).toBe('')
  }

  it('with "reduce motion"', async () => {
    stubMatchMedia((query) => query.includes('prefers-reduced-motion'))
    await start(<Range name="Range" />)
    await settled()
  })

  it('before the library has loaded', async () => {
    vi.doMock('./features', () => {
      throw new Error('offline')
    })
    render(ui(<Range name="Range" />))
    await act(async () => {})
    expect(screen.queryByTestId('ready')).toBeNull()
    await settled()
  })

  it('in forced colours as the item itself', () => {
    const css = readFileSync('src/web/styles/base.css', 'utf8')
    const forced = css.slice(css.indexOf('@media (forced-colors: active)'))
    expect(forced).toMatch(/\[data-marks\] > :has\(> \.menu-mark\) \{[^}]*background: Highlight;/)
    expect(forced).toMatch(/\.menu-mark \{\s*display: none;/)
  })
})

describe('the palette', () => {
  const element = (
    <MotionProvider>
      <Ready />
      <Shell />
    </MotionProvider>
  )
  async function open() {
    const user = userEvent.setup()
    const rpc = shellRpc([sessionRow('agent:main:webchat:a', { display_name: 'First' })])
    renderRoutes([{ path: '/', element, children: webRouteChildren }], {
      initialEntries: ['/home'],
      rpc,
    })
    await screen.findByTestId('ready')
    await screen.findByText('First')
    // Every row 40 pixels under the last one.
    vi.mocked(Element.prototype.getBoundingClientRect).mockImplementation(function (this: Element) {
      const item = this.closest('[cmdk-item]')
      const rows = [...document.querySelectorAll('[cmdk-item]')]
      return new DOMRect(0, item ? rows.indexOf(item) * 40 : 0, 300, 40)
    })
    const again = async () => {
      await user.keyboard('{Control>}k{/Control}')
      const dialog = await screen.findByRole('dialog', { name: 'Command palette' })
      await waitFor(() => expect(mark(dialog).parentElement).toHaveTextContent('First'))
      return dialog
    }
    return { user, dialog: await again(), again }
  }
  /** One ArrowDown as the keyboard sends it; `repeat` while the key is held. */
  const down = (dialog: HTMLElement, repeat = false) =>
    act(async () => {
      fireEvent.keyDown(within(dialog).getByRole('combobox'), { key: 'ArrowDown', repeat })
    })
  const selected = (dialog: HTMLElement) =>
    within(dialog).getByRole('option', { selected: true, hidden: true })

  it('has its mark on the selected row, and glides there at a press', async () => {
    const { dialog } = await open()
    expect(away(mark(dialog))).toBeNull()
    await down(dialog)
    expect(mark(dialog).parentElement).toBe(selected(dialog))
    expect(away(mark(dialog))).toEqual({ x: 0, y: -40 })
  })

  it('is on the row at once while the key is held, and glides again after it', async () => {
    const { dialog } = await open()
    await down(dialog)
    for (let i = 0; i < 5; i++) {
      await down(dialog, true)
      expect(mark(dialog).parentElement).toBe(selected(dialog))
      expect(mark(dialog).style.transform).toBe('')
      // The bar and the Enter hint of the row fade in CSS, and not now.
      expect(mark(dialog).closest('[data-held]')).not.toBeNull()
    }
    expect(readFileSync('src/web/styles/shell.css', 'utf8')).toMatch(
      /\[data-held\] \.palette-item::before,\s*\[data-held\] \.palette-enter \{\s*transition: none;/,
    )
    fireEvent.keyUp(within(dialog).getByRole('combobox'), { key: 'ArrowDown' })
    await act(async () => {})
    expect(away(mark(dialog))).toBeNull()
    expect(mark(dialog).closest('[data-held]')).toBeNull()
    await down(dialog)
    expect(away(mark(dialog))).toEqual({ x: 0, y: -40 })
  })

  it('opens again with its mark on the first row, not coming from where it was', async () => {
    const { user, dialog, again } = await open()
    await down(dialog)
    await down(dialog)
    await user.keyboard('{Escape}')
    await waitFor(() => expect(dialog).not.toBeInTheDocument())
    expect(away(mark(await again()))).toBeNull()
  })
})
