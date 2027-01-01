// What a test of something that moves needs: the provider, a sign that the library is
// there, and the animations the library asks the browser for, which jsdom does not have.
import { use, type ReactNode } from 'react'
import { MotionContext } from '@/web/motion/motion-state'
import { MotionProvider } from '@/web/motion/MotionProvider'
import { stubMatchMedia } from './web'

interface Played {
  el: HTMLElement
  /** What it changes, from and to: `height 0px>200px`. */
  what: string
  playState: 'running' | 'finished' | 'idle'
  /** As the browser does when its time is over. */
  finish(): void
}

const played: Played[] = []

/** What is still on its way. */
export const running = () => played.filter((one) => one.playState === 'running')
export const moves = () => running().map((one) => one.what)
export const finishAll = () => running().forEach((one) => one.finish())

/** Call before each test: the setup of the tests asks for reduced motion. */
export function letThingsMove(reduced = false): void {
  played.length = 0
  stubMatchMedia((query) => reduced && query.includes('prefers-reduced-motion'))
  Object.defineProperty(HTMLElement.prototype, 'animate', {
    configurable: true,
    value(this: HTMLElement, frames: Record<string, unknown[]>) {
      const what = Object.entries(frames)
        .filter(([, values]) => Array.isArray(values))
        .map(([name, values]) => `${name} ${values.join('>')}`)
        .join()
      const one = {
        el: this,
        what,
        playState: 'running' as Played['playState'],
        onfinish: null as (() => void) | null,
        finish() {
          one.playState = 'finished'
          one.onfinish?.()
        },
        cancel() {
          one.playState = 'idle'
        },
        commitStyles() {},
        effect: null,
        currentTime: 0,
      }
      played.push(one)
      return one
    },
  })
}

/** In the page once the library is there. */
const Ready = () => (use(MotionContext).loaded ? <i data-testid="motion-ready" /> : null)

export const withMotion = (children: ReactNode) => (
  <MotionProvider>
    <Ready />
    {children}
  </MotionProvider>
)
