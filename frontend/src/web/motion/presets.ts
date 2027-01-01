import type { Transition, Variants } from 'motion/react'
import type { RefObject } from 'react'

// How things move in the console. Every number of it is here, and the durations and
// curves are those of styles/tokens.css, in the units the library takes
// (presets.test.ts holds the two together). A component names a preset, never a number.
//
// Calm: nothing overshoots, is raised or casts a growing shadow, and what leaves is
// never slower than what comes. Colour on hover, press and focus stays in CSS.

/** `--duration-*` in seconds. */
export const TIME = { fast: 0.12, exit: 0.14, base: 0.2, slow: 0.3, enter: 0.3 } as const

/** `--ease-*` as control points. */
export const EASE = {
  out: [0.2, 0, 0, 1],
  inOut: [0.65, 0, 0.35, 1],
  enter: [0.16, 1, 0.3, 1],
} as const satisfies Record<string, [number, number, number, number]>

const showing: Transition = { duration: TIME.base, ease: EASE.out }
// What pushes its neighbours, or travels, starts and stops softly: with `out` most of
// the way is done in the first three frames, which reads as a jump.
const opening: Transition = { duration: TIME.slow, ease: EASE.inOut }
const closing: Transition = { duration: TIME.base, ease: EASE.inOut }
/** What is clipped on its way out is faint before the edge reaches it. */
const fading: Transition = { duration: TIME.exit, ease: EASE.out }

/** What comes over the page or beside it. */
const arriving: Transition = { duration: TIME.enter, ease: EASE.enter }

/** Where nothing says how it moves. The library's own default is a spring that bounces. */
export const DEFAULT = showing

/** The mark of a menu on its way to the next item, and a row to its new place. */
export const GLIDE: Transition = { duration: TIME.slow, ease: EASE.inOut }

/** The mark where the arrow keys lead it: most of the way is done before the next press. */
export const LED: Transition = { duration: TIME.fast, ease: EASE.out }

/** This many rows of a list may come, go or change places one by one; more at once. */
export const FEW_ROWS = 4

/** A table with more rows is laid out too slowly to open a part of it bit by bit. */
export const LONG_TABLE = 300

/**
 * What opens and closes its own box, so what is below makes room or closes the gap:
 * a row of a list, a group of rows. `custom` is the row's ref.
 */
export const box = {
  here: {
    height: 'auto',
    opacity: 1,
    transition: { height: opening, opacity: opening },
    transitionEnd: { overflow: '' },
  },
  // From its height in pixels. From `auto` the library lays the page out without the box
  // for a moment to measure it, and a list at its end is scrolled up by that.
  away: (row: RefObject<HTMLElement | null>) => ({
    height: row.current ? [row.current.offsetHeight, 0] : 0,
    opacity: 0,
    overflow: 'hidden',
    transition: { height: closing, opacity: fading },
  }),
}

/**
 * What stands over the page, or has its room at once: it fades in, and out where it was.
 * `side` and the ones after it also come a little from where they belong.
 */
const comes = (from: { x?: number; y?: number; scale?: number } = {}): Variants => ({
  here: { opacity: 1, x: 0, y: 0, scale: 1, transition: arriving },
  away: { opacity: 0, ...from, transition: fading },
  // Not from nothing: the page beside it makes its room at once.
  coming: { opacity: 0.35, ...from },
})

/** The ways a `Row` comes and goes. */
export const WAYS = {
  box,
  fade: comes(),
  /** The panel beside the chat, on the right, in a page from right to left, under it, over it. */
  right: comes({ x: 24 }),
  left: comes({ x: -24 }),
  bottom: comes({ y: 16 }),
  over: comes({ scale: 0.985 }),
}

/** A part that opens and closes (Fold.tsx), whatever its size: down, or to the side in a row. */
export const FOLD = {
  y: { open: { height: opening, opacity: opening }, shut: { height: closing, opacity: fading } },
  // A button that takes the place of another one: they change at one pace.
  x: { open: { width: closing, opacity: showing }, shut: { width: closing, opacity: fading } },
}

/** Played on an element that is there already (`useEntrance`). */
export const ENTRANCES = {
  /**
   * The main area when a page is there. Only a fade: a page can hold a request, and the
   * answers of a request never move by an animation. Not from nothing: the page before
   * is gone at once, and an empty frame between the two is a blink.
   */
  page: {
    keyframes: { opacity: [0.35, 1] },
    options: { duration: TIME.enter, ease: EASE.out },
  },
  /** What the phone's bar opens above itself; the page it covers is not drawn (shell.css). */
  phonePage: {
    keyframes: { opacity: [0.35, 1], transform: ['translateY(16px)', 'translateY(0px)'] },
    options: { duration: TIME.enter, ease: EASE.enter },
  },
  /** A row that passed others, where they made room for it: not before they have. */
  row: {
    keyframes: { opacity: [0, 1] },
    options: { duration: TIME.base, delay: TIME.base, ease: EASE.out },
  },
  /**
   * A conversation when it is there: the column above the composer, never the composer.
   * It can hold a request too (a change of the settings), so it only fades.
   */
  transcript: {
    keyframes: { opacity: [0, 1] },
    options: { duration: TIME.enter, ease: EASE.out },
  },
}
