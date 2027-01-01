import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ContextType,
} from 'react'
import type { ReaderContext } from '@/web/motion/motion-state'

// Follow-to-latest scrolling (chat spec "Follow scrolling", "History paging").
//
// While following, new content keeps the end in view. The reader pauses
// following by scrolling up: that intent is read from input events (wheel,
// touch drag, keyboard, a scrollbar drag) the moment they happen, and from a
// scroll position above the last one seen. Nothing suppresses scroll events,
// so a reader's scroll that lands between two chunks still wins. Once paused,
// nothing scrolls programmatically until the reader returns to the end, or
// presses Latest or sends. Content growth then leaves the reading position
// alone (the browser's own scroll anchoring would move it, so it is turned off
// on the scroller). Latest is shown whenever the view is away from the end
// and not following, derived from the measured distance, not from a flag.
// Older history inserted above keeps the visible content in place by
// compensating scrollTop for the height added on top. Any other change above a
// paused reader (a history reload that drops or rebuilds the turns there, as
// after an auto-compaction) is compensated the same way, by the turn they are
// reading: where it was in the content before the render, and where it is after.
//
// Settled turns render with `content-visibility: auto`, so a turn's real
// height is only known once it is near the viewport: the height can change
// with no new content, and a turn laid out at its placeholder height for one
// frame clamps scrollTop. While following, any size change of the content
// keeps the end in view (a ResizeObserver on the scroller's content), and two
// frames after a content change the end is checked again, because a shrink and
// a regrowth inside one frame leave the ResizeObserver silent.
//
// A fold the reader opens (motion/Fold.tsx) is read from its line on, so that line stays
// where it was pressed. When the end goes out of sight by it, following pauses; closing
// that fold goes back to the end, unless the reader has scrolled by hand since.

export const NEAR_END_PX = 48
/** Sub-pixel rounding: closer than this to the end is at the end. */
const AT_END_PX = 1

type Box = Pick<HTMLElement, 'scrollTop' | 'scrollHeight' | 'clientHeight'>

function distanceFromEnd(el: Box) {
  return el.scrollHeight - el.scrollTop - el.clientHeight
}

export function isNearEnd(el: Box) {
  return distanceFromEnd(el) <= NEAR_END_PX
}

/** Turns kept to find the reading position by: the one at the top of the view and the next. */
const ANCHOR_TURNS = 5

interface Anchor {
  el: Element
  /** Where the turn starts in the content, whatever the scroll position is. */
  top: number
}

/** Where *turn* starts in the content of *el*. */
function contentTop(el: HTMLElement, turn: Element): number {
  return turn.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop
}

/** The turns from the top of the view down. */
function readAnchors(el: HTMLElement): Anchor[] {
  const turns = Array.from(el.querySelectorAll('article'))
  const viewTop = el.getBoundingClientRect().top
  // They are in order: the first one that ends below the top edge.
  let low = 0
  let high = turns.length
  while (low < high) {
    const mid = (low + high) >> 1
    if ((turns[mid]?.getBoundingClientRect().bottom ?? 0) > viewTop) high = mid
    else low = mid + 1
  }
  return turns
    .slice(low, low + ANCHOR_TURNS)
    .map((turn) => ({ el: turn, top: contentTop(el, turn) }))
}

const newestTurn = (el: HTMLElement) => Array.from(el.querySelectorAll('article')).at(-1)
const isLive = (turn: HTMLElement | undefined) => turn?.dataset.turnStatus === 'live'

/** The paragraphs of a turn's answer, outside its folded work. */
function paragraphs(turn: HTMLElement | undefined): Element[] {
  const texts = Array.from(turn?.querySelectorAll('.chat-text > *') ?? [])
  const answer = texts.filter((text) => !text.closest('[data-fold]')).at(-1)
  return Array.from(answer?.children ?? [])
}

/**
 * The paragraph at the top of the view while its turn runs, when the work of the turn
 * starts above the view: as the turn ends that work folds, and the text would go up by it.
 */
function readPlace(el: HTMLElement): { index: number; top: number } | null {
  const turn = newestTurn(el)
  if (!isLive(turn)) return null
  const viewTop = el.getBoundingClientRect().top
  const work = turn!.querySelector('.chat-activity, .chat-fold')
  if (!work || work.getBoundingClientRect().top >= viewTop) return null
  const all = paragraphs(turn)
  const index = all.findIndex((p) => p.getBoundingClientRect().bottom > viewTop)
  return index < 0 ? null : { index, top: contentTop(el, all[index]!) }
}

const UP_KEYS = new Set(['PageUp', 'Home', 'ArrowUp'])
const DOWN_KEYS = new Set(['PageDown', 'End', 'ArrowDown', ' '])
const isControl = (target: EventTarget | null) =>
  target instanceof Element && target.closest('button, input, textarea, select') !== null

/** From outside: a scrollbar that appears takes room in it, and is no other size. */
const sizeOf = (el: HTMLElement) => `${el.offsetWidth}x${el.offsetHeight}`

function prefersReducedMotion(): boolean {
  try {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches
  } catch {
    return true
  }
}

export interface FollowScroll {
  /** Attach to the scrolling element. */
  ref: (el: HTMLElement | null) => void
  following: boolean
  /** Not following and the view is away from the end: offer Latest. */
  showLatest: boolean
  /** Scroll to the end and follow again (Latest, send). */
  resume(): void
  /** What the folds in the content ask and say (ReaderContext). */
  folds: NonNullable<ContextType<typeof ReaderContext>>
  /** Call when the reader reaches the top; returns a function to call after inserting older entries. */
  preserveOnPrepend(): () => void
}

/**
 * @param contentVersion changes whenever the transcript content changes
 *   (a counter or the last item's length); growth is detected from it.
 */
export function useFollowScroll(contentVersion: unknown): FollowScroll {
  const elRef = useRef<HTMLElement | null>(null)
  const followingRef = useRef(true)
  const [following, setFollowing] = useState(true)
  const [away, setAway] = useState(false)
  // The last scrollTop seen or set, to tell a move up (the reader) from one down.
  const lastTop = useRef(0)
  // The pointer is held on the scroller itself: a scrollbar drag.
  const dragging = useRef(false)
  const touchY = useRef<number | null>(null)

  // The fold that took the end out of sight: closing it takes the reader back there.
  const openedAt = useRef<HTMLElement | null>(null)
  // An opened fold left the end almost in place: following goes on, but the view waits for
  // new content before it moves. The size the view had then.
  const holds = useRef<string | null>(null)
  // What was opened while following, with the height it had when the end was last in place:
  // one that grows by itself (a thought that loads) can take the end out of sight later.
  const opened = useRef(new Map<HTMLElement, number>())
  // At least what it had: one that is still opening is not as high as it will be.
  const remeasure = () =>
    opened.current.forEach((height, fold) =>
      opened.current.set(fold, Math.max(height, fold.offsetHeight)),
    )

  // The turns a paused reader has in view, as last laid out.
  const anchors = useRef<Anchor[]>([])
  const place = useRef<ReturnType<typeof readPlace>>(null)

  const measure = useCallback(() => {
    const el = elRef.current
    if (!el) return
    setAway(distanceFromEnd(el) > AT_END_PX)
    anchors.current = followingRef.current ? [] : readAnchors(el)
    place.current = followingRef.current ? null : readPlace(el)
  }, [])

  const scrollToEnd = useCallback(
    (smooth: boolean) => {
      const el = elRef.current
      if (!el) return
      const top = el.scrollHeight
      if (typeof el.scrollTo === 'function') {
        el.scrollTo({ top, behavior: smooth && !prefersReducedMotion() ? 'smooth' : 'auto' })
      } else {
        el.scrollTop = top
      }
      lastTop.current = el.scrollTop
      measure()
    },
    [measure],
  )

  const setFollow = useCallback((next: boolean) => {
    // Back at the end: what was opened before that has the size it has.
    if (next && !followingRef.current) opened.current.clear()
    followingRef.current = next
    setFollowing(next)
  }, [])

  /** The reader asked to look further up: stop following now. */
  const readerUp = useCallback(() => {
    openedAt.current = null
    const el = elRef.current
    if (!el || el.scrollTop <= 0 || !followingRef.current) return
    setFollow(false)
  }, [setFollow])

  // A move up pauses following; reaching the end by moving down resumes it.
  // A smooth scroll to the end (Latest) only moves down, so it never pauses.
  const onScroll = useCallback(() => {
    const el = elRef.current
    if (!el) return
    const top = el.scrollTop
    const movedUp = top < lastTop.current - AT_END_PX
    lastTop.current = top
    if (followingRef.current) {
      // Near the end without input this is scrollTop clamped by content
      // that got shorter, not the reader.
      if (movedUp && (dragging.current || !isNearEnd(el))) setFollow(false)
    } else if (!movedUp && isNearEnd(el)) {
      setFollow(true)
    }
    measure()
  }, [measure, setFollow])

  const onWheel = useCallback(
    (e: WheelEvent) => {
      if (e.deltaY < 0 && !e.ctrlKey) readerUp()
      else openedAt.current = null
    },
    [readerUp],
  )
  const onKeyDown = useCallback(
    (e: KeyboardEvent) => {
      if (UP_KEYS.has(e.key) || (e.key === ' ' && e.shiftKey)) readerUp()
      // Space on a button presses it, and scrolls from everywhere else.
      else if (DOWN_KEYS.has(e.key) && !(e.key === ' ' && isControl(e.target)))
        openedAt.current = null
    },
    [readerUp],
  )
  const onTouchStart = useCallback((e: TouchEvent) => {
    touchY.current = e.touches[0]?.clientY ?? null
  }, [])
  const onTouchMove = useCallback(
    (e: TouchEvent) => {
      const y = e.touches[0]?.clientY
      if (y === undefined) return
      // The finger moving down drags the content down: scrolling up.
      if (touchY.current !== null && y > touchY.current) readerUp()
      else openedAt.current = null
      touchY.current = y
    },
    [readerUp],
  )
  const onPointerDown = useCallback((e: PointerEvent) => {
    if (e.target !== elRef.current) return
    dragging.current = true
    openedAt.current = null
  }, [])
  useEffect(() => {
    const release = () => {
      dragging.current = false
    }
    window.addEventListener('pointerup', release)
    window.addEventListener('pointercancel', release)
    return () => {
      window.removeEventListener('pointerup', release)
      window.removeEventListener('pointercancel', release)
    }
  }, [])

  // Size changes of the content (turns rendering at their real height) keep
  // the end in view while following; they are not new content. So do size
  // changes of the scroller itself: the composer below it grows with text,
  // attachments and the queue, and a shorter view at the same scrollTop
  // would leave the newest content under the composer.
  const resizeObserver = useRef<ResizeObserver | null>(null)
  const observeContent = useCallback(
    (el: HTMLElement | null) => {
      resizeObserver.current?.disconnect()
      resizeObserver.current = null
      if (!el || typeof ResizeObserver === 'undefined') return
      let size = sizeOf(el)
      const observer = new ResizeObserver(() => {
        const resized = sizeOf(el) !== size
        size = sizeOf(el)
        if (!followingRef.current || distanceFromEnd(el) <= AT_END_PX) return measure()
        if (isNearEnd(el) && holds.current === sizeOf(el)) return measure()
        // Something took the end out of sight. An opened fold: it is read from its line on,
        // as when it opened. Anything else, the panel beside the chat or what comes below it:
        // the end comes back. Then a fold is not asked: it may have grown before, unseen.
        const grown = [...opened.current].find(
          ([fold, height]) => el.contains(fold) && fold.offsetHeight > height + AT_END_PX,
        )
        if (grown && !resized && !isNearEnd(el)) {
          openedAt.current = grown[0]
          setFollow(false)
          measure()
          return
        }
        holds.current = null
        remeasure()
        scrollToEnd(false)
      })
      const content = el.firstElementChild
      if (content) observer.observe(content)
      observer.observe(el)
      resizeObserver.current = observer
    },
    [measure, scrollToEnd, setFollow],
  )

  // Every handler is stable, so the list (and what gets detached) is too.
  const listeners = useMemo(
    (): Array<[string, EventListener]> => [
      ['scroll', onScroll],
      ['wheel', onWheel as EventListener],
      ['keydown', onKeyDown as EventListener],
      ['touchstart', onTouchStart as EventListener],
      ['touchmove', onTouchMove as EventListener],
      ['pointerdown', onPointerDown as EventListener],
    ],
    [onScroll, onWheel, onKeyDown, onTouchStart, onTouchMove, onPointerDown],
  )
  const detach = useCallback(() => {
    const el = elRef.current
    if (el) for (const [type, fn] of listeners) el.removeEventListener(type, fn)
  }, [listeners])

  const ref = useCallback(
    (el: HTMLElement | null) => {
      if (el === elRef.current) return
      detach()
      elRef.current = el
      observeContent(el)
      if (el) {
        el.style.overflowAnchor = 'none'
        for (const [type, fn] of listeners) {
          el.addEventListener(type, fn, { passive: true })
        }
        lastTop.current = el.scrollTop
        if (followingRef.current) scrollToEnd(false)
      }
    },
    [detach, listeners, observeContent, scrollToEnd],
  )

  // After every render, before the paint: when what is above a paused reader
  // changed height, move the view with the turn they are reading. A render that
  // changed nothing above it moves nothing. No turn of theirs left: stay put.
  useLayoutEffect(() => {
    const el = elRef.current
    if (!el || followingRef.current) return
    const at = place.current
    const turn = newestTurn(el)
    const same = at && !isLive(turn) && paragraphs(turn)[at.index]
    const kept = same
      ? { el: same, top: at.top }
      : anchors.current.find((anchor) => el.contains(anchor.el))
    if (!kept) return
    const moved = contentTop(el, kept.el) - kept.top
    if (Math.abs(moved) <= AT_END_PX) return
    // Content that got shorter may have clamped scrollTop already.
    const clamped = el.scrollTop < lastTop.current && distanceFromEnd(el) <= AT_END_PX
    el.scrollTop = (clamped ? lastTop.current : el.scrollTop) + moved
    lastTop.current = el.scrollTop
    measure()
  })

  // New content: follow (and check again once it has rendered), or leave the
  // reader where they are.
  useLayoutEffect(() => {
    if (!followingRef.current) {
      measure()
      return
    }
    holds.current = null
    // What grew with the new content (work that goes on in an opened fold) is at the end now.
    remeasure()
    scrollToEnd(false)
    let inner = 0
    const outer = requestAnimationFrame(() => {
      inner = requestAnimationFrame(() => {
        const el = elRef.current
        if (el && followingRef.current && distanceFromEnd(el) > AT_END_PX) scrollToEnd(false)
      })
    })
    return () => {
      cancelAnimationFrame(outer)
      cancelAnimationFrame(inner)
    }
  }, [contentVersion, measure, scrollToEnd])

  useEffect(
    () => () => {
      detach()
      resizeObserver.current?.disconnect()
    },
    [detach],
  )

  const resume = useCallback(() => {
    openedAt.current = null
    holds.current = null
    opened.current.clear()
    setFollow(true)
    scrollToEnd(true)
  }, [scrollToEnd, setFollow])

  const preserveOnPrepend = useCallback(() => {
    const el = elRef.current
    if (!el) return () => {}
    const before = el.scrollHeight
    const top = el.scrollTop
    return () => {
      const added = el.scrollHeight - before
      el.scrollTop = top + added
      lastTop.current = el.scrollTop
      measure()
    }
  }, [measure])

  const folds = useMemo(
    () => ({
      opens(fold: HTMLElement) {
        const el = elRef.current
        if (!el?.contains(fold) || !followingRef.current) return
        if (isNearEnd(el)) {
          holds.current = sizeOf(el)
          opened.current.set(fold, fold.offsetHeight)
        } else {
          openedAt.current = fold
          setFollow(false)
        }
      },
      closes(fold: HTMLElement) {
        const turn = elRef.current ? newestTurn(elRef.current) : undefined
        // The turn has just ended above what a paused reader has in view.
        return !place.current || isLive(turn) || !turn?.contains(fold)
      },
      closed(fold: HTMLElement) {
        opened.current.delete(fold)
        // Also with a fold around it: then it is out of sight too.
        if (openedAt.current && fold.contains(openedAt.current)) resume()
      },
    }),
    [resume, setFollow],
  )

  return { ref, folds, following, showLatest: !following && away, resume, preserveOnPrepend }
}
