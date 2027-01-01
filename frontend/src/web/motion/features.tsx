// What moves things, loaded after the first paint, in a chunk of its own
// (MotionProvider.tsx). The entry draws the same without it, so nothing the entry
// imports may import this library: its smallest part is larger than what the entry
// has left.
import { animate } from 'motion/mini'
import { domMax, MotionGlobalConfig, type FeatureBundle } from 'motion/react'
import * as m from 'motion/react-m'
import { Motion } from './Motion'
import type { MarkProps } from './Mark'
import { ENTRANCES, GLIDE } from './presets'

export const features: FeatureBundle = domMax

/**
 * With "reduce motion" everything is instant, fades too. It is said here and nowhere
 * else, to the library as a whole: its own setting for this lets fades run, and an
 * element reads it only when it is first drawn.
 */
export function reduce(reduced: boolean): void {
  MotionGlobalConfig.skipAnimations = reduced
}

/** Plays an entrance on an element that is there already and is not redrawn for it. */
export function play(el: HTMLElement, what: keyof typeof ENTRANCES): void {
  const { keyframes, options } = ENTRANCES[what]
  // The library leaves the last frame on the element: nothing of it is needed there,
  // and an opacity or a transform of its own would keep a layer.
  void animate(el, keyframes, options).then(() => {
    for (const property of Object.keys(keyframes)) el.style.removeProperty(property)
  })
}

/** The mark that glides (Mark.tsx). */
export function MovingMark({ of, className }: MarkProps) {
  return (
    <Motion>
      <m.span aria-hidden className={className} layoutId={of} transition={{ layout: GLIDE }} />
    </Motion>
  )
}
