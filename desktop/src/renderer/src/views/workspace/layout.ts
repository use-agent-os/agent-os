import { CHAT_MIN } from '~/views/trading/desk/desk-logic'

/**
 * Where the workspace panel goes and how wide it is (design.md D1). Pure, so
 * every rule is a unit test; modelled on the BOOK's `bookConcession`.
 *
 * The width is the column's outer width W, gutter included: the chat gets
 * `frameWidth - W`, and the card inside the column is `W - 12`.
 */

export { CHAT_MIN }
/** The narrowest the panel is shown beside the chat. */
export const PANEL_MIN = 340
/** The preferred width until the user picks one. */
export const PANEL_DEFAULT = 440
/** The widest the panel goes beside the chat. */
export const PANEL_MAX = 760
/** The separator's keyboard step, and with Shift. */
export const PANEL_STEP = 16
export const PANEL_STEP_LARGE = 64
/** What a single click on the separator steps through, in order. */
export const PANEL_PRESETS: readonly number[] = [PANEL_MIN, PANEL_DEFAULT, PANEL_MAX]

export type Presentation = 'side' | 'sheet'

/**
 * Why the panel is a sheet. `expanded`: the user asked for it, and can dock
 * it again. `no-chat` and `no-room`: forced, the dock control says which.
 */
export type SheetReason = 'expanded' | 'no-chat' | 'no-room'

export interface PanelLayoutInput {
  /**
   * The width of the frame the panel would share with the chat (the Chat
   * mode session route's body), or null when there is no such frame: Trading
   * mode, the full desk, Flows, Projects, any route without a conversation.
   */
  frameWidth: number | null
  /** The stored preferred width (clamped here; never rewritten). */
  preferred: number
  /** The user expanded the panel over the window. */
  expanded: boolean
}

export type PanelLayout =
  | { presentation: 'side'; width: number; reason: null }
  | { presentation: 'sheet'; width: null; reason: SheetReason }

/** A stored or dragged width, kept between the panel's limits and rounded to a pixel. */
export function clampPanelWidth(width: number): number {
  if (!Number.isFinite(width)) return PANEL_DEFAULT
  return Math.round(Math.min(PANEL_MAX, Math.max(PANEL_MIN, width)))
}

/** Whether a frame this wide holds the narrowest panel beside the chat's floor. */
export function frameHoldsPanel(frameWidth: number): boolean {
  return frameWidth - PANEL_MIN >= CHAT_MIN
}

/**
 * The widest the panel may be in this frame: the chat keeps its floor, the
 * panel its limits. Null when the frame cannot hold the panel at all.
 */
export function widestPanel(frameWidth: number): number | null {
  if (!frameHoldsPanel(frameWidth)) return null
  return Math.min(PANEL_MAX, Math.floor(frameWidth - CHAT_MIN))
}

/**
 * Side or sheet, and the side width. A sheet when there is no Chat-mode
 * frame, when the user expanded the panel, or when the frame cannot hold a
 * 340 px panel beside a 560 px chat. Beside the chat the panel takes its
 * preferred width while the chat keeps 560 px, else the largest width that
 * leaves the chat 560 px; the preferred width is never rewritten.
 */
export function panelLayout({ frameWidth, preferred, expanded }: PanelLayoutInput): PanelLayout {
  if (frameWidth === null) return { presentation: 'sheet', width: null, reason: 'no-chat' }
  const widest = widestPanel(frameWidth)
  // A forced sheet outranks the user's choice: the dock control says why
  // it cannot dock, rather than offering a dock that does nothing.
  if (widest === null) return { presentation: 'sheet', width: null, reason: 'no-room' }
  if (expanded) return { presentation: 'sheet', width: null, reason: 'expanded' }
  return { presentation: 'side', width: Math.min(clampPanelWidth(preferred), widest), reason: null }
}

/**
 * A new preferred width from the separator: the width on screen moved by
 * `delta` (positive = wider, toward the chat), kept within the panel's
 * limits and within what the frame can give, so what the user sees is what
 * is stored.
 */
export function resizedWidth(shown: number, delta: number, frameWidth: number | null): number {
  const next = clampPanelWidth(shown + delta)
  const widest = frameWidth === null ? null : widestPanel(frameWidth)
  return widest === null ? next : Math.min(next, widest)
}

/**
 * The width a click on the separator steps to: the next preset above the
 * width on screen, back to the first after the last. Presets the frame
 * cannot give are skipped, and the widest it can give takes their place,
 * so a click always changes something while there is room to change.
 */
export function steppedWidth(shown: number, frameWidth: number | null): number {
  const widest = frameWidth === null ? PANEL_MAX : (widestPanel(frameWidth) ?? PANEL_MIN)
  const stops = PANEL_PRESETS.filter((w) => w <= widest)
  if (!stops.includes(widest)) stops.push(widest)
  return stops.find((w) => w > shown) ?? stops[0]!
}
