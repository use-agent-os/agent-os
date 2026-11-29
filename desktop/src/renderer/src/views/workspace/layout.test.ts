import { describe, expect, it } from 'vitest'
import { SIDEBAR_DEFAULT } from '~/stores/ui'
import {
  CHAT_MIN,
  clampPanelWidth,
  frameHoldsPanel,
  PANEL_DEFAULT,
  PANEL_MAX,
  PANEL_MIN,
  PANEL_STEP,
  PANEL_STEP_LARGE,
  panelLayout,
  resizedWidth,
  steppedWidth,
  widestPanel,
} from './layout'

/** The frame beside the sidebar at a window width: the session route's body. */
const frame = (windowWidth: number, sidebar = SIDEBAR_DEFAULT) => windowWidth - sidebar

const side = (frameWidth: number, preferred = PANEL_DEFAULT, expanded = false) =>
  panelLayout({ frameWidth, preferred, expanded })

describe('workspace panel layout: side or sheet', () => {
  it('uses the constants design.md D1 names, and the chat floor the BOOK uses', () => {
    expect([PANEL_MIN, PANEL_DEFAULT, PANEL_MAX, CHAT_MIN]).toEqual([340, 440, 760, 560])
    expect(SIDEBAR_DEFAULT).toBe(220)
  })

  it('default window: beside the chat, the chat keeping its floor', () => {
    // 1200 wide, sidebar 220: a 980 px frame. The preferred 440 is cut to 420.
    const layout = side(frame(1200))
    expect(layout).toEqual({ presentation: 'side', width: 420, reason: null })
    expect(frame(1200) - layout.width!).toBe(CHAT_MIN)
  })

  it('minimum window: a sheet, because no 340 px panel fits beside a 560 px chat', () => {
    expect(side(frame(900))).toEqual({ presentation: 'sheet', width: null, reason: 'no-room' })
  })

  it('Trading mode, the full desk and routes without a chat: a sheet', () => {
    expect(panelLayout({ frameWidth: null, preferred: 440, expanded: false })).toEqual({
      presentation: 'sheet',
      width: null,
      reason: 'no-chat',
    })
  })

  it('narrowing while open: side, then a sheet once the frame cannot hold both', () => {
    expect(side(frame(1400)).presentation).toBe('side')
    expect(side(900).presentation).toBe('side')
    expect(side(899).presentation).toBe('sheet')
    expect(side(frame(899)).presentation).toBe('sheet')
  })

  it('switches exactly where frame − 340 reaches 560', () => {
    expect(frameHoldsPanel(PANEL_MIN + CHAT_MIN)).toBe(true)
    expect(frameHoldsPanel(PANEL_MIN + CHAT_MIN - 1)).toBe(false)
    expect(side(PANEL_MIN + CHAT_MIN)).toEqual({ presentation: 'side', width: 340, reason: null })
  })

  it('expanded: a sheet the user can dock again', () => {
    expect(side(frame(1400), 440, true)).toEqual({
      presentation: 'sheet',
      width: null,
      reason: 'expanded',
    })
  })

  it('a forced sheet outranks the expanded flag, so the dock control can say why', () => {
    expect(side(frame(900), 440, true).reason).toBe('no-room')
    expect(panelLayout({ frameWidth: null, preferred: 440, expanded: true }).reason).toBe('no-chat')
  })
})

describe('workspace panel layout: the width concession', () => {
  it('takes the preferred width while the chat keeps 560 px', () => {
    expect(side(1400, 600).width).toBe(600)
    expect(side(1160, 600).width).toBe(600)
  })

  it('else the largest width that leaves 560 px, never under 340', () => {
    expect(side(1100, 600).width).toBe(540)
    expect(side(960, 600).width).toBe(400)
    expect(side(900, 600).width).toBe(340)
  })

  it('preferred width restored: a concession never rewrites the preference', () => {
    const preferred = 600
    expect(side(960, preferred).width).toBe(400)
    // Nothing was stored by the concession: the same preference, a wider frame.
    expect(side(1400, preferred).width).toBe(600)
  })

  it('keeps a stored width between the limits, and an unreadable one at the default', () => {
    expect(clampPanelWidth(100)).toBe(PANEL_MIN)
    expect(clampPanelWidth(9999)).toBe(PANEL_MAX)
    expect(clampPanelWidth(520.6)).toBe(521)
    expect(clampPanelWidth(Number.NaN)).toBe(PANEL_DEFAULT)
    expect(side(3000, 9999).width).toBe(PANEL_MAX)
    expect(side(3000, 10).width).toBe(PANEL_MIN)
  })

  it('knows the widest panel a frame can give', () => {
    expect(widestPanel(980)).toBe(420)
    expect(widestPanel(3000)).toBe(PANEL_MAX)
    expect(widestPanel(899)).toBeNull()
  })
})

describe('workspace panel layout: resizing', () => {
  it('drag: 80 px toward the chat makes the panel 80 px wider, within its limits', () => {
    expect(resizedWidth(440, 80, 1400)).toBe(520)
    expect(resizedWidth(720, 80, 3000)).toBe(PANEL_MAX)
    expect(resizedWidth(380, -80, 1400)).toBe(PANEL_MIN)
  })

  it('never stores more than the frame can show', () => {
    // At the default window the panel shows 420: a drag wider stays at 420.
    expect(resizedWidth(420, 80, 980)).toBe(420)
    expect(resizedWidth(420, -16, 980)).toBe(404)
  })

  it('keyboard: three steps toward the chat are 48 px; Shift steps 64', () => {
    let width = 440
    for (let i = 0; i < 3; i++) width = resizedWidth(width, PANEL_STEP, 1400)
    expect(width).toBe(488)
    expect(resizedWidth(440, PANEL_STEP_LARGE, 1400)).toBe(504)
  })

  it('a click steps 340 → 440 → 760 → 340', () => {
    expect(steppedWidth(340, 1400)).toBe(440)
    expect(steppedWidth(440, 1400)).toBe(760)
    expect(steppedWidth(760, 1400)).toBe(340)
    expect(steppedWidth(500, 1400)).toBe(760)
  })

  it('a click skips the presets the frame cannot give, and steps to its widest instead', () => {
    // 980 px frame: the widest is 420.
    expect(steppedWidth(420, 980)).toBe(340)
    expect(steppedWidth(340, 980)).toBe(420)
    // 1100 px frame: 340, 440, then 540 in place of 760.
    expect(steppedWidth(440, 1100)).toBe(540)
    expect(steppedWidth(540, 1100)).toBe(340)
  })
})
