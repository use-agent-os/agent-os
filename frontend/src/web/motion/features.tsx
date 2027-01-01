// What moves things, loaded after the first paint, in a chunk of its own
// (MotionProvider.tsx). The entry draws the same without it, so nothing the entry
// imports may import this library: its smallest part is larger than what the entry
// has left.
import { animate } from 'motion/mini'
import { domMax, MotionConfig, MotionGlobalConfig, type FeatureBundle } from 'motion/react'
import * as m from 'motion/react-m'
import { memo, useCallback, useRef } from 'react'
import { Motion } from './Motion'
import type { Pace } from './Mark'
import { ENTRANCES, GLIDE, LED } from './presets'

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

/** Takes something to where it is from `by` beside it (line.ts). */
export function glide(el: HTMLElement, by: number): void {
  void animate(el, { transform: [`translateX(${by}px)`, 'translateX(0px)'] }, GLIDE).then(() =>
    el.style.removeProperty('transform'),
  )
}

/**
 * The mark that glides (Mark.tsx). Drawn once and never again while its item is the
 * current one: the library measures what is drawn again, and the mark would glide after
 * a label that grew instead of standing on it.
 */
export const MovingMark = memo(function MovingMark(props: {
  id: string
  className: string
  radius?: number
  pace: Exclude<Pace, 'still'>
}) {
  const menu = useRef<Element | null>(null)
  // Where a point is in the menu, not on the screen. The library measures the last mark
  // as it goes and the new one when it is there, and a page can scroll in between: one
  // that is shorter with the other tab does. The menu outlives the mark, so it is kept.
  const inMenu = useCallback(({ x, y }: { x: number; y: number }) => {
    const box = menu.current?.getBoundingClientRect()
    if (!menu.current || !box) return { x, y }
    return { x: x - box.left + menu.current.scrollLeft, y: y - box.top + menu.current.scrollTop }
  }, [])
  return (
    <Motion>
      <MotionConfig transformPagePoint={inMenu}>
        <m.span
          ref={(el) => {
            if (el) menu.current = el.closest('[data-marks]')
          }}
          aria-hidden
          className={props.className}
          style={{ borderRadius: props.radius }}
          layoutId={props.id}
          transition={{ layout: props.pace === 'quick' ? LED : GLIDE }}
        />
      </MotionConfig>
    </Motion>
  )
})
