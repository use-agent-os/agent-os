import './pet.css'
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { useRpc } from '@/app/providers'
import {
  PET_FRAME_H,
  PET_FRAME_W,
  dragDirection,
  petFrames,
  petLoopMs,
  petPlaysOnce,
  petSheetUrl,
  petStateRow,
  rowFrameCounts,
  sheetGeometry,
  type DragDirection,
  type PetBubble,
  type PetState,
  type SheetGeometry,
} from '@shared/pet'
import { t, type MessageKey } from '~/i18n'
import { useLive } from '~/stores/live'
import { useSettings } from '~/stores/settings'
import { bindPetSignals, usePet } from '~/stores/pet'
import {
  anchorFromPixels,
  defaultAnchor,
  parseStoredAnchor,
  petClaimsPress,
  petYieldsAt,
  pixelsFromAnchor,
  pointInRect,
  sheetHitBox,
  type PetAnchor,
  type Size,
} from './logic'

const POS_KEY = 'agentos-desktop.petPosition'

interface Sheet extends SheetGeometry {
  /** Real frames per row, the whole row counted (see rowFrameCounts, petFrames). */
  frames: number[]
  /** The pixels could not be read; every row runs the full stride. */
  tainted?: boolean
}

function loadAnchor(size: Size, win: Size): PetAnchor | null {
  try {
    return parseStoredAnchor(JSON.parse(localStorage.getItem(POS_KEY) || 'null'), size, win)
  } catch {
    return null
  }
}

function saveAnchor(anchor: PetAnchor): void {
  try {
    localStorage.setItem(POS_KEY, JSON.stringify(anchor))
  } catch {
    /* storage unavailable */
  }
}

/** The window's inner size, re-read on every resize. */
function subscribeWindow(onChange: () => void): () => void {
  // The last resize event of a burst can fire before the metrics settle;
  // read once more on the next frame so the pet ends on the final size.
  let frame = 0
  const onResize = () => {
    onChange()
    cancelAnimationFrame(frame)
    frame = requestAnimationFrame(onChange)
  }
  window.addEventListener('resize', onResize)
  return () => {
    window.removeEventListener('resize', onResize)
    cancelAnimationFrame(frame)
  }
}
function readWindow(): string {
  return `${window.innerWidth}x${window.innerHeight}`
}
function useWindowSize(): Size {
  const key = useSyncExternalStore(subscribeWindow, readWindow)
  const [w, h] = key.split('x').map(Number)
  return { w: w ?? 0, h: h ?? 0 }
}

/** Alpha threshold at or below which a frame counts as transparent padding. */
const BLANK_ALPHA = 8
/** Sample every Nth pixel: enough to catch any sprite, cheap on an 11-row sheet. */
const SAMPLE_STRIDE = 4

/**
 * Decode the sheet once and measure which frames of each row are real.
 * Runs off the loaded <img> on a scratch canvas; a decode failure leaves
 * every row at the full stride, which is what the petdex web app does.
 */
function measureSheet(img: HTMLImageElement): Sheet | null {
  const geometry = sheetGeometry(img.naturalWidth, img.naturalHeight)
  if (!geometry) return null
  const full = Array.from({ length: geometry.rows }, () => 6)
  let tainted = false
  try {
    const canvas = document.createElement('canvas')
    canvas.width = img.naturalWidth
    canvas.height = img.naturalHeight
    const ctx = canvas.getContext('2d', { willReadFrequently: true })
    if (!ctx) return { ...geometry, frames: full }
    ctx.drawImage(img, 0, 0)
    const isBlank = (col: number, row: number) => {
      const data = ctx.getImageData(col * PET_FRAME_W, row * PET_FRAME_H, PET_FRAME_W, PET_FRAME_H)
      for (let y = 0; y < PET_FRAME_H; y += SAMPLE_STRIDE) {
        for (let x = 0; x < PET_FRAME_W; x += SAMPLE_STRIDE) {
          if (data.data[(y * PET_FRAME_W + x) * 4 + 3]! > BLANK_ALPHA) return false
        }
      }
      return true
    }
    // Count the whole row: a one-shot state (failed) plays every frame it
    // has; petFrames caps the looping ones back to petdex's stride.
    return { ...geometry, frames: rowFrameCounts(geometry, isBlank, geometry.cols) }
  } catch (err) {
    tainted = true
    console.warn('[pet] could not measure sheet frames', err)
    return { ...geometry, frames: full, tainted }
  }
}

/** Display pixels around a press that still count as the pet: a strand of hair should grab it. */
const HIT_SLOP = 3

/**
 * Is the sprite drawn under this press, in the frame showing right now?
 * Reads the frame the walk is on from the live background-position and one
 * small patch of the sheet. Null when that cannot be known (unreadable
 * pixels, a style that is not plain px).
 */
function opaqueUnder(
  el: HTMLElement,
  img: HTMLImageElement | null,
  sheet: Sheet | null,
  size: Size,
  x: number,
  y: number,
): boolean | null {
  if (!img || !sheet || sheet.tainted) return null
  const rect = el.getBoundingClientRect()
  const cs = getComputedStyle(el)
  const bg = { x: parseFloat(cs.backgroundPositionX), y: parseFloat(cs.backgroundPositionY) }
  if (!Number.isFinite(bg.x) || !Number.isFinite(bg.y)) return null
  const box = sheetHitBox(
    { x: x - rect.left, y: y - rect.top },
    bg,
    { w: sheet.cols * size.w, h: sheet.rows * size.h },
    { w: img.naturalWidth, h: img.naturalHeight },
    { w: PET_FRAME_W, h: PET_FRAME_H },
    HIT_SLOP,
  )
  if (!box) return false
  try {
    const canvas = document.createElement('canvas')
    canvas.width = box.w
    canvas.height = box.h
    const ctx = canvas.getContext('2d', { willReadFrequently: true })
    if (!ctx) return null
    ctx.drawImage(img, box.x, box.y, box.w, box.h, 0, 0, box.w, box.h)
    const alpha = ctx.getImageData(0, 0, box.w, box.h).data
    for (let i = 3; i < alpha.length; i += 4) if (alpha[i]! > BLANK_ALPHA) return true
    return false
  } catch {
    return null
  }
}

/** The bubble's text: its catalog line with `{name}` values filled in. */
function bubbleText(bubble: PetBubble): string {
  let text: string = t(bubble.key as MessageKey) ?? bubble.key
  for (const [name, value] of Object.entries(bubble.vars ?? {})) {
    text = text.replace(`{${name}}`, String(value))
  }
  return text
}

/** Room above the pet a bubble needs; nearer the top, it hangs below her. */
const BUBBLE_ROOM = 44
/** Keep a bubble's centre this far in from the window's sides. */
const BUBBLE_EDGE = 72

/** Events a claimed press must not leave behind on the control under the pet. */
const SWALLOWED = ['click', 'dblclick', 'dragstart', 'selectstart'] as const

/**
 * The petdex mascot floating over the window: one sheet, one row per state,
 * the row's real frames stepped by CSS the way the petdex web app animates.
 * Drag it anywhere (the spot is remembered) and it runs the way it is pulled;
 * click it and it waves back, click it three times quickly and it jumps.
 */
export function PetOverlay() {
  const rpc = useRpc()
  const pet = useSettings((s) => s.settings.pet)
  useEffect(() => bindPetSignals(rpc), [rpc])
  if (!pet.enabled || !pet.slug) return null
  return <PetSprite slug={pet.slug} scale={pet.scale} />
}

function PetSprite({ slug, scale }: { slug: string; scale: number }) {
  const state = usePet((s) => s.state)
  const bubble = usePet((s) => s.bubble)
  const poke = usePet((s) => s.poke)
  // More turns streaming at once, a quicker run (petLoopMs).
  const liveTurns = useLive((s) => s.ids.size)
  // Set while she is dragged: she runs the way the pointer pulls her.
  const [dragDir, setDragDir] = useState<DragDirection | null>(null)
  const [sheet, setSheet] = useState<Sheet | null>(null)
  const win = useWindowSize()
  // Whole pixels: a fractional frame width puts every step on a sub-pixel
  // boundary and the sprite shimmers.
  const w = Math.max(1, Math.round(PET_FRAME_W * scale))
  const h = Math.max(1, Math.round(PET_FRAME_H * scale))
  const size: Size = { w, h }
  // The spot is kept as a share of the free space, so a resized window
  // carries the pet along and can never strand it off screen.
  const [anchor, setAnchor] = useState<PetAnchor>(
    () => loadAnchor(size, win) ?? defaultAnchor(size, win),
  )
  const ref = useRef<HTMLButtonElement>(null)
  const url = petSheetUrl(slug)
  // The pointer effect binds once; these keep it reading current values
  // without re-binding a window listener on every animation frame of a drag.
  const anchorRef = useRef(anchor)
  const sizeRef = useRef(size)
  const winRef = useRef(win)
  const pokeRef = useRef(poke)
  const sheetRef = useRef<Sheet | null>(null)
  const imgRef = useRef<HTMLImageElement | null>(null)

  // Measure the sheet once per pet: the grid says which rows exist, the
  // alpha says how many frames each row really has.
  useEffect(() => {
    let cancelled = false
    const img = new Image()
    // Needed to read pixels back in measureSheet; the pet scheme allows it.
    img.crossOrigin = 'anonymous'
    img.onload = () => {
      if (cancelled) return
      imgRef.current = img
      setSheet(measureSheet(img))
    }
    img.onerror = () => {
      if (cancelled) return
      imgRef.current = null
      setSheet(null)
    }
    img.src = url
    return () => {
      cancelled = true
    }
  }, [url])

  // Keep the window listener's view of the live values current. Ref writes
  // belong in an effect, not in render (react-hooks/refs).
  useEffect(() => {
    anchorRef.current = anchor
    sizeRef.current = size
    winRef.current = win
    pokeRef.current = poke
    sheetRef.current = sheet
  })

  // Pointer handling lives on the window, not on the sprite, and the sprite
  // itself is `pointer-events: none` (pet.css). A mascot that takes pointer
  // events is a mascot that silently disables whatever it stands on — the
  // audit found it eating the composer's route button and a ledger card's
  // "Inspect tx"/"View transaction". Now the press is only the pet's when
  // nothing is stacked above the pet there AND either no control claims that
  // point or the press lands on the drawn sprite itself (petClaimsPress).
  useEffect(() => {
    let live: { dx: number; dy: number; lastX: number; moved: boolean } | null = null
    let latest = anchorRef.current
    // The pet does not take pointer events, so the click, a native drag of a
    // draggable row, or a text selection would still start on the element
    // below it. A claimed press swallows them until the gesture is over.
    let releaseTimer = 0
    const swallow = (ev: Event) => {
      ev.preventDefault()
      ev.stopPropagation()
    }
    const guard = (on: boolean) => {
      for (const type of SWALLOWED) {
        if (on) window.addEventListener(type, swallow, true)
        else window.removeEventListener(type, swallow, true)
      }
    }

    const onMove = (e: PointerEvent) => {
      if (!live) return
      live.moved = true
      const step = e.clientX - live.lastX
      live.lastX = e.clientX
      setDragDir((prev) => dragDirection(prev, step))
      latest = anchorFromPixels(
        { x: e.clientX - live.dx, y: e.clientY - live.dy },
        sizeRef.current,
        winRef.current,
      )
      setAnchor(latest)
    }
    const onUp = () => {
      const d = live
      live = null
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      if (!d) return
      setDragDir(null)
      // The click (and a second click's dblclick) follows pointerup in the
      // same task, so dropping the guard on the next one is late enough.
      clearTimeout(releaseTimer)
      releaseTimer = window.setTimeout(() => guard(false), 0)
      if (d.moved) saveAnchor(latest)
      else pokeRef.current()
    }
    const onDown = (e: PointerEvent) => {
      // Read the node here, not when the listener binds: the sprite only
      // mounts once the sheet has decoded, which is after this effect runs.
      const el = ref.current
      if (live) return
      // A new press is a new gesture: anything the last claimed one had to
      // swallow has been dispatched by now. Do not wait on the release timer,
      // which a throttled window can run late.
      clearTimeout(releaseTimer)
      guard(false)
      if (!el || e.button !== 0) return
      const rect = el.getBoundingClientRect()
      if (!pointInRect(rect, e.clientX, e.clientY)) return
      // Topmost test: a sheet or menu drawn over the pet must keep the press.
      el.style.pointerEvents = 'auto'
      const top = document.elementFromPoint(e.clientX, e.clientY)
      el.style.pointerEvents = ''
      if (top !== el) return
      // A control under the see-through part of the box keeps the press.
      // `e.target` is already the element BELOW the pet, because the pet does
      // not take pointer events.
      const onControl = petYieldsAt(e.target as Element | null)
      const opaque = onControl
        ? opaqueUnder(el, imgRef.current, sheetRef.current, sizeRef.current, e.clientX, e.clientY)
        : null
      if (!petClaimsPress(onControl, opaque)) return
      e.preventDefault()
      e.stopPropagation()
      clearTimeout(releaseTimer)
      guard(true)
      live = {
        dx: e.clientX - rect.left,
        dy: e.clientY - rect.top,
        lastX: e.clientX,
        moved: false,
      }
      latest = anchorRef.current
      window.addEventListener('pointermove', onMove)
      window.addEventListener('pointerup', onUp)
      window.addEventListener('pointercancel', onUp)
    }
    window.addEventListener('pointerdown', onDown, true)
    return () => {
      window.removeEventListener('pointerdown', onDown, true)
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      clearTimeout(releaseTimer)
      guard(false)
    }
  }, [])

  if (!sheet) return null
  const pos = pixelsFromAnchor(anchor, size, win)
  const shown: PetState = dragDir ? (dragDir === 'left' ? 'runLeft' : 'runRight') : state
  const row = petStateRow(shown, sheet.rows)
  const frames = petFrames(shown, sheet.frames[row] ?? 1)
  // steps(n, jump-none) needs two frames; a one-frame row has nothing to play.
  const once = petPlaysOnce(shown) && frames > 1
  const style: React.CSSProperties = {
    width: w,
    height: h,
    backgroundImage: `url("${url}")`,
    backgroundSize: `${sheet.cols * w}px ${sheet.rows * h}px`,
    backgroundPositionY: `${-row * h}px`,
    ['--pet-frame-w' as string]: `${w}px`,
    ['--pet-frames' as string]: String(frames),
    ['--pet-loop' as string]: `${petLoopMs(shown, frames, liveTurns)}ms`,
    left: pos.x,
    top: pos.y,
  }

  const below = pos.y < BUBBLE_ROOM
  const bubbleX = Math.min(
    Math.max(pos.x + w / 2, BUBBLE_EDGE),
    Math.max(BUBBLE_EDGE, win.w - BUBBLE_EDGE),
  )

  return (
    <>
      {bubble && (
        <div
          className="pet-bubble"
          data-below={below ? 'true' : 'false'}
          role="status"
          aria-live="polite"
          style={{ left: bubbleX, top: below ? pos.y + h : pos.y }}
        >
          {bubbleText(bubble)}
        </div>
      )}
      <button
        // A new row restarts the walk from its first frame, as Hermes does.
        key={row}
        ref={ref}
        type="button"
        className="pet app-no-drag"
        data-state={shown}
        data-frames={frames}
        data-once={once ? 'true' : 'false'}
        data-measured={sheet.tainted ? 'false' : 'true'}
        aria-label={`Pet: ${shown}`}
        title={slug}
        style={style}
        // Keyboard and assistive tech still reach it as an ordinary button; the
        // pointer path is the window listener above, which cannot swallow a click.
        onClick={() => poke()}
      />
    </>
  )
}
