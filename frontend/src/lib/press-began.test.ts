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

/** How long the press goes on by now: 0 for none. */
const held = () => now - presses.began()
const tick = () => new Promise((done) => setTimeout(done))
const space = { key: ' ' }

it.each<[string, () => void]>([
  ['another key', () => fireEvent.keyUp(button, { key: 'Shift' })],
  ['a Space typed before it', () => fireEvent.keyUp(field, space)],
  ['another pointer', () => fireEvent.pointerUp(field, { pointerId: 7 })],
  ['the field that had the focus', () => fireEvent.blur(field)],
])('a pointer that is held is not ended by %s', async (_what, event) => {
  fireEvent.pointerDown(button, { pointerId: 1 })
  now += 600
  event()
  await tick()
  expect(held()).toBe(600)
  fireEvent.pointerUp(button, { pointerId: 1 })
  expect(held()).toBe(600) // Its click comes now.
  await tick()
  expect(held()).toBe(0)
})

it('a Space that repeats is the one press, until it is let go', async () => {
  fireEvent.keyDown(button, space)
  now += 600
  fireEvent.keyDown(button, { ...space, repeat: true })
  expect(held()).toBe(600)
  fireEvent.keyUp(button, space)
  await tick()
  expect(held()).toBe(0)
})

it('Enter clicks at once and is not noted', () => {
  fireEvent.keyDown(button, { key: 'Enter' })
  now += 600
  expect(held()).toBe(0)
})

it('the end of one press is not that of the next', async () => {
  fireEvent.pointerDown(button)
  fireEvent.pointerUp(button)
  now += 20
  fireEvent.pointerDown(button)
  await tick()
  now += 600
  expect(held()).toBe(600)
})

it.each<[string, () => void]>([
  ['taken away', () => fireEvent.pointerCancel(button)],
  ['let go elsewhere', () => fireEvent.pointerUp(field)],
  ['left with the window', () => fireEvent.blur(window)],
])('a pointer that is %s leaves nothing', async (_how, event) => {
  fireEvent.pointerDown(button)
  event()
  await tick()
  now += 600
  expect(held()).toBe(0)
})

it('hears nothing any more once it is stopped', () => {
  const removed = vi.spyOn(window, 'removeEventListener')
  const added = vi.spyOn(window, 'addEventListener')
  onTestFinished(() => void vi.restoreAllMocks())
  watchPresses().stop()
  expect(removed.mock.calls).toEqual(added.mock.calls)
})
