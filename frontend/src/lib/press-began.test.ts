import { fireEvent } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { watchPresses } from './press-began'

let now = 1_000
let presses: ReturnType<typeof watchPresses>
const button = document.body.appendChild(document.createElement('button'))
const field = document.body.appendChild(document.createElement('input'))

beforeEach(() => {
  now += 10_000
  vi.spyOn(performance, 'now').mockImplementation(() => now)
  vi.spyOn(Event.prototype, 'timeStamp', 'get').mockImplementation(() => now)
  presses = watchPresses()
})
afterEach(() => {
  presses.stop()
  vi.restoreAllMocks()
})

/** How long ago the press of this click began. Only a pointer counts its clicks. */
const click = (detail: 0 | 1) => {
  fireEvent.click(button, { detail })
  return now - presses.began()
}
const tick = () => new Promise((done) => setTimeout(done))
const space = { key: ' ' }

it.each<[string, () => void]>([
  ['another key is let go', () => fireEvent.keyUp(button, { key: 'Shift' })],
  [
    'Space is typed in a field',
    () => [fireEvent.keyDown(field, space), fireEvent.keyUp(field, space)],
  ],
  ['Enter clicks something else', () => [fireEvent.keyDown(field, { key: 'Enter' }), click(0)]],
  ['the field that had the focus loses it', () => fireEvent.blur(field)],
  ['the window loses the focus', () => fireEvent.blur(window)],
])('a pointer that is held is as old as it is, though %s', async (_what, event) => {
  fireEvent.pointerDown(button)
  now += 600
  event()
  await tick()
  fireEvent.pointerUp(button)
  expect(click(1)).toBe(600)
})

it('each press of a pointer begins anew', () => {
  fireEvent.pointerDown(button)
  now += 600
  fireEvent.pointerDown(button)
  now += 80
  expect(click(1)).toBe(80)
})

it('a Space that is held is as old as it is, also when a pointer is pressed and it repeats', async () => {
  fireEvent.keyDown(button, space)
  now += 600
  fireEvent.keyDown(button, { ...space, repeat: true })
  fireEvent.pointerDown(field)
  fireEvent.pointerUp(field)
  fireEvent.keyUp(button, space)
  expect(click(0)).toBe(600) // Its click comes right after.
  await tick()
  expect(click(0)).toBe(0)
})

it('the end of one Space is not that of the next', async () => {
  fireEvent.keyDown(button, space)
  fireEvent.keyUp(button, space)
  now += 20
  fireEvent.keyDown(button, space)
  await tick()
  now += 600
  expect(click(0)).toBe(600)
})

it('a Space that is held while the focus goes is old when it repeats, and else gone', async () => {
  fireEvent.keyDown(button, space)
  fireEvent.blur(window)
  now += 600
  expect(click(0)).toBe(0)
  // A browser clicks for it after all when it repeats.
  fireEvent.keyDown(button, { ...space, repeat: true })
  fireEvent.keyUp(button, space)
  expect(click(0)).toBe(Infinity)
})

it('a click without a press begins now, whatever became of a press before it', () => {
  fireEvent.pointerDown(button)
  now += 600
  expect(click(0)).toBe(0)
})

it('a shortcut begins now, also after a click', () => {
  fireEvent.pointerDown(button)
  now += 600
  expect(click(1)).toBe(600)
  fireEvent.keyDown(button, { key: 'Enter', metaKey: true })
  expect(now - presses.began()).toBe(0)
})

it('hears nothing any more once it is stopped', () => {
  const removed = vi.spyOn(window, 'removeEventListener')
  const added = vi.spyOn(window, 'addEventListener')
  onTestFinished(() => void vi.restoreAllMocks())
  watchPresses().stop()
  expect(removed.mock.calls).toEqual(added.mock.calls)
})

it('an Enter that is held clicks again and again, each time as old as it is', () => {
  const enter = { key: 'Enter' }
  fireEvent.keyDown(button, enter)
  expect(click(0)).toBe(0)
  now += 600
  fireEvent.keyDown(button, { ...enter, repeat: true })
  expect(click(0)).toBe(600)
  fireEvent.keyUp(button, enter)
  expect(click(0)).toBe(0)
})

it('what a held key does by itself is as old as it is', () => {
  fireEvent.keyDown(field, { key: 'Escape' })
  expect(now - presses.began()).toBe(0)
  now += 600
  fireEvent.keyDown(field, { key: 'Escape', repeat: true })
  expect(now - presses.began()).toBe(600)
  fireEvent.blur(window)
  fireEvent.keyDown(field, { key: 'Escape', repeat: true })
  expect(now - presses.began()).toBe(Infinity)
})

it('what answers as the button goes down began with it, whatever was clicked before', () => {
  fireEvent.pointerDown(button)
  click(1)
  now += 5_000
  fireEvent.pointerDown(field)
  fireEvent.mouseDown(field)
  expect(now - presses.began()).toBe(0)
})

it('a shortcut with Cmd, whose end nobody hears of, makes no later click old', () => {
  fireEvent.keyDown(button, { key: 'Enter', metaKey: true })
  now += 600
  expect(click(0)).toBe(0)
})

describe('another key goes down while one is held', () => {
  const SPACE = { key: ' ', code: 'Space' }
  const ENTER = { key: 'Enter', code: 'Enter' }
  const ESCAPE = { key: 'Escape', code: 'Escape' }
  const down = (key: object, repeat = false) => fireEvent.keyDown(button, { ...key, repeat })
  const up = (key: object) => fireEvent.keyUp(button, key)
  /** What the key answers with: Space as it is let go, Enter as it goes down, Escape by itself. */
  const acts = (key: object) => {
    if (key === SPACE) up(SPACE)
    return key === ESCAPE ? now - presses.began() : click(0)
  }
  const HELD = [
    ['Space', SPACE],
    ['Enter', ENTER],
    ['Escape', ESCAPE],
  ] as const
  const OTHER = [
    ['Shift', { key: 'Shift', code: 'ShiftLeft' }],
    ['Control', { key: 'Control', code: 'ControlLeft' }],
    ['Caps Lock', { key: 'CapsLock', code: 'CapsLock' }],
    ['a letter', { key: 'j', code: 'KeyJ' }],
    ['Enter', ENTER],
    ['Space', SPACE],
  ] as const
  const TABLE = HELD.flatMap(([held, key]) =>
    OTHER.filter(([other]) => other !== held).flatMap(([other, touched]) =>
      (['tapped', 'kept'] as const).map((how) => [held, other, how, key, touched] as const),
    ),
  )

  it.each(TABLE)('%s held, %s %s: as old as it is', async (_held, _other, how, key, touched) => {
    down(key)
    now += 400
    down(touched)
    if (how === 'tapped') up(touched)
    await tick()
    now += 200
    down(key, true)
    expect(acts(key)).toBe(600)
  })

  it.each(TABLE)('%s pressed after %s was %s: begins then', async (_h, _o, how, key, touched) => {
    down(touched)
    now += 400
    if (how === 'tapped') up(touched)
    await tick()
    now += 200
    down(key)
    expect(acts(key)).toBe(0)
  })

  it.each([
    ['tapped', true],
    ['kept', false],
  ])('a shortcut with Cmd begins then, also with Shift %s', (_how, ends) => {
    down({ key: 'Shift', code: 'ShiftLeft' })
    if (ends) up({ key: 'Shift', code: 'ShiftLeft' })
    now += 600
    down({ ...ENTER, metaKey: true })
    expect(now - presses.began()).toBe(0)
  })

  it('of two that are held each has its own beginning, whichever is let go first', async () => {
    for (const first of [SPACE, ENTER]) {
      down(SPACE)
      now += 300
      down(ENTER)
      expect(click(0)).toBe(0) // Enter clicks as it goes down.
      now += 300
      if (first === ENTER) up(ENTER)
      up(SPACE)
      expect(click(0)).toBe(600)
      await tick()
      if (first === SPACE) {
        down(ENTER, true)
        expect(click(0)).toBe(300)
        up(ENTER)
      }
    }
  })

  it('a Space that was not seen to begin is old when it is let go', () => {
    up(SPACE)
    expect(click(0)).toBe(Infinity)
  })
})
