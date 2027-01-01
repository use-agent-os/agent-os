// What moves things, loaded after the first paint, in a chunk of its own
// (MotionProvider.tsx). The entry draws the same without it, so nothing the entry
// imports may import this library: its smallest part is larger than what the entry
// has left.
import { animate } from 'motion/mini'
import {
  domMax,
  MotionConfig,
  MotionGlobalConfig,
  visualElementStore,
  type FeatureBundle,
} from 'motion/react'
import * as m from 'motion/react-m'
import { memo, useCallback, useRef } from 'react'
import { Motion } from './Motion'
import type { Pace } from './Mark'
import { ENTRANCES, FOLD, GLIDE, LED } from './presets'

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

/**
 * Opens or closes a part (Fold.tsx), from how it was last seen. It has its whole size when
 * this is called, and has it again at the end.
 */
export function fold(
  el: HTMLElement,
  axis: 'x' | 'y',
  from: { width: number; height: number; opacity: number },
  open: boolean,
  arrived: () => void,
) {
  const side = axis === 'x' ? 'width' : 'height'
  const whole = axis === 'x' ? el.offsetWidth : el.offsetHeight
  const clean = () => ['overflow', side, 'opacity'].forEach((name) => el.style.removeProperty(name))
  el.style.overflow = 'hidden'
  const going = animate(
    el,
    {
      [side]: [`${from[side]}px`, `${open ? whole : 0}px`],
      opacity: [from.opacity, open ? 1 : 0],
    },
    FOLD[axis][open ? 'open' : 'shut'],
  )
  void going.then(() => {
    arrived()
    clean()
  })
  return {
    complete: () => going.complete(),
    cancel() {
      going.cancel()
      clean()
    },
  }
}

/** What is on its way there is there, now. */
export function arrive(el: HTMLElement): void {
  visualElementStore.get(el)?.values.forEach((value) => value.animation?.complete())
}

/** Takes something to where it is from `by` beside it (line.ts). */
export function glide(el: HTMLElement, by: number) {
  const going = animate(el, { transform: [`translateX(${by}px)`, 'translateX(0px)'] }, GLIDE)
  void going.then(() => el.style.removeProperty('transform'))
  return going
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
