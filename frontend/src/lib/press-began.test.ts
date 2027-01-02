import { fireEvent } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, onTestFinished, vi } from 'vitest'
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
