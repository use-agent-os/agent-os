import { createContext, use, useLayoutEffect, useRef, useState, type RefObject } from 'react'

export type Loaded = typeof import('./features')

export interface MotionState {
  /** What moves things, or null until it has loaded. */
  loaded: Loaded | null
  reduced: boolean
}

/** Without a provider (a test of one component) nothing moves. */
export const MotionContext = createContext<MotionState>({ loaded: null, reduced: false })

/**
 * What scrolls the folds in it (Fold.tsx), when it keeps the reader's place. All are
 * called before the next paint.
 */
export const ReaderContext = createContext<{
  /** It has the size now that it will open to. */
  opens(fold: HTMLElement): void
  /** Whether it may take its time, or must be closed at once. */
  closes(fold: HTMLElement): boolean
  closed(fold: HTMLElement): void
} | null>(null)

/**
 * For `initial`: where an element comes from, or false when it must be there at once.
 * An element that waited out of sight for a chunk would be missing.
 */
export function useFrom<T extends string>(from: T): T | false {
  const { loaded, reduced } = use(MotionContext)
  return loaded && !reduced ? from : false
}

/** Plays an entrance once, the first time `there` is true. */
export function useEntrance(
  what: Parameters<Loaded['play']>[1],
  target: RefObject<HTMLElement | null> | string,
  there = true,
): void {
  const { loaded, reduced } = use(MotionContext)
  const done = useRef(false)
  // Before paint, so it never shows for a moment before it comes.
  useLayoutEffect(() => {
    if (!there || done.current) return
    done.current = true
    const el = typeof target === 'string' ? document.getElementById(target) : target.current
    if (el && !reduced) loaded?.play(el, what)
  }, [there, loaded, reduced, target, what])
}

/**
 * Whether it changed since it was first drawn. What is there when a page opens comes in
 * with the page; only what follows has an entrance of its own.
 */
export function useChanged(value: unknown): boolean {
  const [first] = useState(value)
  const [changed, setChanged] = useState(false)
  if (!changed && value !== first) setChanged(true)
  return changed || value !== first
}
