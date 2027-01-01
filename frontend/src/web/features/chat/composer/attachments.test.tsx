// The attachments of the composer: one that is removed is gone at once, and the others glide
// along their line, but only where there is one. Under a request nothing moves at all.
import { stubMatchMedia } from '@/test/web'
import { act, render, screen } from '@testing-library/react'
import { use } from 'react'
import { afterAll, beforeEach, expect, it, vi } from 'vitest'
import type { PendingAttachment } from '@/views/chat/logic'
import { MotionContext } from '@/web/motion/motion-state'
import { MotionProvider } from '@/web/motion/MotionProvider'
import { Steady, useSteady } from '@/web/motion/Steady'
import { AttachmentTray } from './parts'

const moves: string[] = []
/** How many of them were ended before their time. */
let ended = 0
/** Each of them has come to its end by itself. */
let arrive: (() => void)[] = []
const originals = new Map<string, PropertyDescriptor | undefined>()
function stub(name: string, descriptor: PropertyDescriptor) {
  originals.set(name, Object.getOwnPropertyDescriptor(HTMLElement.prototype, name))
  Object.defineProperty(HTMLElement.prototype, name, { configurable: true, ...descriptor })
}
/** jsdom has no layout: two chips in a line, each 100 wide, a line 50 high. */
const index = (el: Element) => [...(el.parentElement?.children ?? [])].indexOf(el)
const chip = (el: Element) => el.classList.contains('chat-chip')
stub('offsetLeft', {
  get(this: HTMLElement) {
    return chip(this) ? (index(this) % 2) * 100 : 0
  },
})
stub('offsetTop', {
  get(this: HTMLElement) {
    return chip(this) ? Math.floor(index(this) / 2) * 50 : 0
  },
})
stub('offsetHeight', {
  get(this: HTMLElement) {
    return Math.ceil(this.querySelectorAll('.chat-chip').length / 2) * 50
  },
})
stub('getBoundingClientRect', {
  value(this: HTMLElement) {
    return new DOMRect(this.offsetLeft, this.offsetTop, 100, this.offsetHeight)
  },
})
stub('animate', {
  value: vi.fn(function (this: HTMLElement, to: Record<string, unknown[]>) {
    const what = Object.entries(to).map(([name, [first]]) => `${name} from ${String(first)}`)
    moves.push(`${(this.textContent ?? '').slice(0, 1)} ${what.join()}`)
    const one = {
      ...{ cancel() {}, finish: () => void ended++, commitStyles() {}, playState: 'running' },
      onfinish: null as (() => void) | null,
    }
    arrive.push(() => one.onfinish?.())
    return one
  }),
})
afterAll(() => {
  for (const [name, original] of originals) {
    if (original) Object.defineProperty(HTMLElement.prototype, name, original)
    else delete (HTMLElement.prototype as unknown as Record<string, unknown>)[name]
  }
})

const file = (name: string, i: number): PendingAttachment =>
  ({ local_id: i, name, size: 0, mime: 'text/plain', kind: 'text' }) as unknown as PendingAttachment
const ALL = ['a', 'b', 'c'].map(file)
const chips = () => [...document.querySelectorAll('.chat-chip')].map((el) => el.textContent)
const Ready = () => (use(MotionContext).loaded ? <i data-testid="ready" /> : null)
const Request = () => {
  useSteady(true)
  return null
}
const ui = (keep: string, asks = false) => (
  <MotionProvider>
    <Ready />
    <Steady>
      {asks ? <Request /> : null}
      <AttachmentTray
        attachments={ALL.filter((att) => keep.includes(att.name))}

        onRemove={() => {}}
      />
    </Steady>
  </MotionProvider>
)

beforeEach(() => {
  moves.length = 0
  // The setup of the tests asks for reduced motion.
  stubMatchMedia(() => false)
})

async function start(keep: string, asks?: boolean) {
  const view = render(ui(keep, asks))
  await screen.findByTestId('ready')
  moves.length = 0
  return view
}

it('takes the removed one away at once and lets the other glide along the line', async () => {
  const { rerender } = await start('ab')
  rerender(ui('b'))
  expect(chips()).toEqual(['b'])
  expect(moves).toEqual(['b transform from translateX(100px)'])
})

it('glides nothing when there is more than one line', async () => {
  const { rerender } = await start('abc')
  rerender(ui('bc'))
  expect(chips()).toEqual(['b', 'c'])
  expect(moves).toEqual([])
})

it('has arrived when a request comes while it is on its way', async () => {
  const { rerender } = await start('ab')
  ended = 0
  rerender(ui('b'))
  expect(ended).toBe(0)
  rerender(ui('b', true))
  expect(ended).toBe(1)
})

it('has arrived then also when there was another change on its way', async () => {
  const { rerender } = await start('ab')
  ended = 0
  rerender(ui('b'))
  rerender(ui('bc'))
  rerender(ui('bc', true))
  expect(ended).toBe(1)
})

it('has nothing to end when what was on its way has arrived, or was stopped', async () => {
  const { rerender } = await start('ab')
  arrive = []
  rerender(ui('b'))
  await act(async () => arrive.forEach((end) => end()))
  ended = 0
  rerender(ui('b', true))
  expect(ended).toBe(0)
  // One chip that glides again, before it was there: one glide to end, not two.
  rerender(ui('ab'))
  rerender(ui('b'))
  rerender(ui('ab'))
  ended = 0
  rerender(ui('ab', true))
  expect(ended).toBe(1)
})

it('moves nothing under a request', async () => {
  const { rerender } = await start('ab', true)
  rerender(ui('b', true))
  expect(chips()).toEqual(['b'])
  rerender(ui('', true))
  expect(document.querySelector('.chat-tray')).toBeNull()
  expect(moves).toEqual([])
})
