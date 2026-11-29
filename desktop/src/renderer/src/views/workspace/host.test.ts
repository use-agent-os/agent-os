import { afterEach, describe, expect, it } from 'vitest'
import {
  claimHost,
  createPanelHost,
  PANEL_ID,
  restoreScroll,
  scrollMarks,
  tabStops,
  trapTab,
} from './host'

afterEach(() => {
  document.body.innerHTML = ''
})

function cards() {
  const side = document.createElement('section')
  const sheet = document.createElement('section')
  document.body.append(side, sheet)
  return { side, sheet }
}

describe('the panel host', () => {
  it('is one display-contents element carrying the panel id', () => {
    const host = createPanelHost()
    expect(host.className).toBe('wsp-host')
    expect(host.id).toBe(PANEL_ID)
  })

  it('moves between cards without being rebuilt, and marks the card it left', () => {
    const host = createPanelHost()
    const child = document.createElement('div')
    host.appendChild(child)
    const { side, sheet } = cards()
    claimHost(host, side)
    expect(host.parentElement).toBe(side)
    claimHost(host, sheet)
    expect(host.parentElement).toBe(sheet)
    expect(host.firstElementChild).toBe(child)
    expect(side.dataset.vacated).toBe('true')
    expect(sheet.dataset.vacated).toBeUndefined()
    claimHost(host, side)
    expect(side.dataset.vacated).toBeUndefined()
    expect(sheet.dataset.vacated).toBe('true')
  })

  it('carries scroll offsets and focus across the move', () => {
    const host = createPanelHost()
    const scroller = document.createElement('div')
    const button = document.createElement('button')
    host.append(scroller, button)
    const { side, sheet } = cards()
    claimHost(host, side)
    scroller.scrollTop = 120
    scroller.scrollLeft = 30
    button.focus()
    const marks = scrollMarks(host)
    expect(marks).toEqual([{ el: scroller, top: 120, left: 30 }])
    const focused = claimHost(host, sheet)
    expect(focused).toBe(button)
    expect(document.activeElement).toBe(button)
    expect([scroller.scrollTop, scroller.scrollLeft]).toEqual([120, 30])
    // A browser forgets offsets of an element taken out of the document.
    scroller.scrollTop = 0
    restoreScroll(marks)
    expect(scroller.scrollTop).toBe(120)
  })

  it('does nothing when the host is already in that card', () => {
    const host = createPanelHost()
    const { side } = cards()
    claimHost(host, side)
    expect(claimHost(host, side)).toBeNull()
    expect(side.dataset.vacated).toBeUndefined()
  })
})

describe('the sheet tab trap', () => {
  function sheet() {
    const root = document.createElement('div')
    root.innerHTML = `
      <button id="a">a</button>
      <button id="roving" tabindex="-1">roving</button>
      <div aria-hidden="true"><button id="hidden">hidden</button></div>
      <div inert><button id="inert">inert</button></div>
      <input id="b" />
      <button id="off" disabled>off</button>
      <div id="c" tabindex="0">c</div>`
    document.body.appendChild(root)
    return root
  }
  const key = (shiftKey = false) => new KeyboardEvent('keydown', { key: 'Tab', shiftKey })

  it('reaches only what Tab can reach in the visible tab', () => {
    expect(tabStops(sheet()).map((el) => el.id)).toEqual(['a', 'b', 'c'])
  })

  it('wraps at both ends and leaves the middle to the browser', () => {
    const root = sheet()
    root.querySelector<HTMLElement>('#c')!.focus()
    expect(trapTab(root, key())).toBe(true)
    expect(document.activeElement?.id).toBe('a')
    expect(trapTab(root, key(true))).toBe(true)
    expect(document.activeElement?.id).toBe('c')
    root.querySelector<HTMLElement>('#b')!.focus()
    expect(trapTab(root, key())).toBe(false)
  })

  it('wraps from a focused element that is not a tab stop itself (a roving row)', () => {
    // Rows of a roving list hold tabindex -1 except one; the arrow keys move
    // focus among them without moving the stop.
    const root = document.createElement('div')
    root.innerHTML = `
      <button id="first">first</button>
      <div role="tree">
        <button id="r1" tabindex="0">r1</button>
        <button id="r2" tabindex="-1">r2</button>
        <button id="r3" tabindex="-1">r3</button>
      </div>`
    document.body.appendChild(root)
    root.querySelector<HTMLElement>('#r2')!.focus()
    expect(trapTab(root, key())).toBe(true)
    expect(document.activeElement?.id).toBe('first')

    // Backward from a roving row with a stop before it: the browser's own move.
    root.querySelector<HTMLElement>('#r3')!.focus()
    expect(trapTab(root, key(true))).toBe(false)

    // Backward from before every stop wraps to the last.
    const lead = document.createElement('div')
    lead.tabIndex = -1
    root.prepend(lead)
    lead.focus()
    expect(trapTab(root, key(true))).toBe(true)
    expect(document.activeElement?.id).toBe('r1')
  })
})
