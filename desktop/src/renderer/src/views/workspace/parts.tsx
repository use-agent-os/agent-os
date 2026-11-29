import './workspace-panel.css'
import { Check, CircleAlert, Copy, TriangleAlert, X, type LucideIcon } from 'lucide-react'
import {
  useEffect,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type KeyboardEvent,
  type ReactNode,
  type Ref,
} from 'react'
import { toast } from 'sonner'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'

/**
 * The parts both workspace tabs share (design-ui.md section 4). Presentational
 * only: no store, no gateway. Styling lives in workspace-panel.css; neither
 * tab restyles these.
 */

/** How long a wait stays silent, so a fast answer never flashes it. */
export const WAIT_DELAY_MS = 150
/** How long the command chip's copy glyph reads as done. */
export const COPY_DONE_MS = 1200

// ── Icon button ────────────────────────────────────────────────────────────

export interface IconButtonProps extends Omit<
  ButtonHTMLAttributes<HTMLButtonElement>,
  'children' | 'title' | 'aria-label' | 'aria-pressed' | 'aria-disabled'
> {
  /** The lucide glyph, drawn 16 px at stroke 1.75. */
  icon: LucideIcon
  /** Accessible name; also the tooltip while the control is on. */
  label: string
  /** Why the control is off. Set: aria-disabled, still focusable, the reason is the tooltip, clicks do nothing. */
  offReason?: string
  /**
   * An action is in flight. Set: aria-disabled, still focusable (focus stays
   * where the user left it), clicks do nothing; the tooltip stays the label.
   */
  busy?: boolean
  /** Toggle state; renders aria-pressed when defined (pressed wears foreground 8 %). */
  pressed?: boolean
  /** The underlying button, for callers that move focus to it. */
  ref?: Ref<HTMLButtonElement>
}

/**
 * The app's ghost icon button with the panel's additions. A control that is
 * off for a reason takes `offReason`; one that waits on its own action takes
 * `busy`. Neither uses the `disabled` attribute: a disabled control drops
 * the focus it holds, and the user is left on the page's body.
 */
export function IconButton({
  icon: Icon,
  label,
  offReason,
  busy = false,
  pressed,
  onClick,
  ref,
  ...rest
}: IconButtonProps) {
  const off = offReason !== undefined
  return (
    <Button
      {...rest}
      ref={ref}
      variant="ghost"
      size="icon"
      aria-label={label}
      title={off ? offReason : label}
      aria-disabled={off || busy ? true : undefined}
      aria-pressed={pressed}
      onClick={off || busy ? (event) => event.preventDefault() : onClick}
    >
      <Icon size={16} strokeWidth={1.75} aria-hidden />
    </Button>
  )
}

// ── Text button ────────────────────────────────────────────────────────────

export interface LinkButtonProps {
  /** The words, sentence case ("Try again"). */
  children: ReactNode
  /** What the button does. */
  onClick: () => void
  /** -1 where the keyboard has another way to the same action. */
  tabIndex?: number
}

/** A text button in the signal colour: `.wsp-link`. */
export function LinkButton({ children, onClick, tabIndex }: LinkButtonProps) {
  return (
    <button type="button" className="wsp-link" tabIndex={tabIndex} onClick={onClick}>
      {children}
    </button>
  )
}

// ── State screen ───────────────────────────────────────────────────────────

/** Omitted = nothing is wrong yet; warn = waiting on the user; danger = a request failed. */
export type StateTone = 'warn' | 'danger'

export interface StateScreenProps {
  /** The tile's lucide glyph, drawn 20 px at stroke 1.5. */
  icon: LucideIcon
  /** Tile colour and meaning; danger also gives the screen role="alert". */
  tone?: StateTone
  /** The headline. */
  title: ReactNode
  /** One or two sentences under the title; may hold inline <code> built as JSX. */
  body?: ReactNode
  /** The gateway's own message, verbatim, in mono and selectable. */
  detail?: string
  /** A shell command, shown in a CommandChip under the body. */
  command?: string
  /** Push buttons (the app's Button) under the body; at most one primary. */
  actions?: ReactNode
  /** An in-place failure under the actions ("Could not start…"), role="alert". */
  error?: string
}

/** A centred state screen: tile, title, body and the next step. `.wsp-state`. */
export function StateScreen({
  icon: Icon,
  tone,
  title,
  body,
  detail,
  command,
  actions,
  error,
}: StateScreenProps) {
  return (
    <div className="wsp-state" data-tone={tone} role={tone === 'danger' ? 'alert' : undefined}>
      <div className="wsp-state__tile" aria-hidden="true">
        <Icon size={20} strokeWidth={1.5} aria-hidden />
      </div>
      <p className="wsp-state__title">{title}</p>
      {body ? <p className="wsp-state__body">{body}</p> : null}
      {detail ? (
        <p className="wsp-state__detail" data-selectable>
          {detail}
        </p>
      ) : null}
      {command ? <CommandChip command={command} /> : null}
      {actions ? <div className="wsp-state__actions">{actions}</div> : null}
      {error ? (
        <p className="wsp-state__error" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  )
}

// ── Wait ───────────────────────────────────────────────────────────────────

export interface WaitProps {
  /** What is happening, in words ("Loading"); the status's text. */
  label: string
}

/**
 * "Status is a word": a pulsing dot and what is happening, `role="status"`.
 * Renders nothing for the first WAIT_DELAY_MS, so a fast answer never shows it.
 */
export function Wait({ label }: WaitProps) {
  const [shown, setShown] = useState(false)
  useEffect(() => {
    const id = window.setTimeout(() => setShown(true), WAIT_DELAY_MS)
    return () => window.clearTimeout(id)
  }, [])
  if (!shown) return null
  return (
    <div className="wsp-wait" role="status">
      <span className="wsp-wait__dot" aria-hidden="true" />
      {label}
    </div>
  )
}

// ── Banner and note ────────────────────────────────────────────────────────

/** warn = something to act on; danger = something failed. */
export type BannerTone = 'warn' | 'danger'

/** A text button at the end of a banner or note. */
export interface StripAction {
  /** The words ("Try again"). */
  label: string
  /** What it does. */
  onClick: () => void
}

export interface BannerProps {
  /** Colour and glyph: TriangleAlert for warn, CircleAlert for danger. */
  tone: BannerTone
  /** The first sentence, in the foreground ink. */
  text: ReactNode
  /** An optional second sentence, in the muted ink. */
  rest?: ReactNode
  /** An optional text button after the sentence. */
  action?: StripAction
  /** Set to show the 24 × 24 dismiss button; called when it is pressed. */
  onDismiss?: () => void
}

/** One strip between a tab's chrome and its content, `role="alert"`. Wraps, never truncates. */
export function Banner({ tone, text, rest, action, onDismiss }: BannerProps) {
  const Glyph = tone === 'danger' ? CircleAlert : TriangleAlert
  const dismiss = t('workspace.banner.dismiss')
  return (
    <div className="wsp-banner" data-tone={tone} role="alert">
      <Glyph size={14} strokeWidth={1.75} aria-hidden />
      <p className="wsp-banner__text">
        {text}
        {rest ? (
          <>
            {' '}
            <span>{rest}</span>
          </>
        ) : null}
      </p>
      {action ? <LinkButton onClick={action.onClick}>{action.label}</LinkButton> : null}
      {onDismiss ? (
        <button
          type="button"
          className="wsp-banner__close"
          aria-label={dismiss}
          title={dismiss}
          onClick={onDismiss}
        >
          <X size={14} strokeWidth={1.75} aria-hidden />
        </button>
      ) : null}
    </div>
  )
}

export interface NoteProps {
  /** The strip's glyph, 14 px, in the panel's quietest ink. */
  icon: LucideIcon
  /** The sentence. */
  text: ReactNode
  /** An optional second sentence. */
  rest?: ReactNode
  /** An optional text button after the sentence. */
  action?: StripAction
}

/** The banner's strip without alarm, `role="note"`. */
export function Note({ icon: Icon, text, rest, action }: NoteProps) {
  return (
    <div className="wsp-note" role="note">
      <Icon size={14} strokeWidth={1.75} aria-hidden />
      <p className="wsp-note__text">
        {text}
        {rest ? (
          <>
            {' '}
            <span>{rest}</span>
          </>
        ) : null}
      </p>
      {action ? <LinkButton onClick={action.onClick}>{action.label}</LinkButton> : null}
    </div>
  )
}

// ── Command chip ───────────────────────────────────────────────────────────

export interface CommandChipProps {
  /** Exactly what is copied; the "$ " prompt is drawn by CSS and never copied. */
  command: string
  /** The copy button's label and tooltip. Default "Copy command". */
  copyLabel?: string
  /** The toast after a copy. Default "Command copied". */
  copiedMessage?: string
}

/** A command on the well ground with a copy button. `.wsp-cmd`. */
export function CommandChip({ command, copyLabel, copiedMessage }: CommandChipProps) {
  // A fresh stamp per copy, so a second copy restarts the done glyph's hold.
  const [doneAt, setDoneAt] = useState<number | null>(null)
  useEffect(() => {
    if (doneAt === null) return
    const id = window.setTimeout(() => setDoneAt(null), COPY_DONE_MS)
    return () => window.clearTimeout(id)
  }, [doneAt])
  const label = copyLabel ?? t('workspace.cmd.copy')
  const copy = () => {
    navigator.clipboard.writeText(command).then(
      () => {
        setDoneAt(performance.now())
        toast.success(copiedMessage ?? t('workspace.cmd.copied'))
      },
      () => toast.error(t('workspace.copyFailed')),
    )
  }
  const done = doneAt !== null
  const Glyph = done ? Check : Copy
  return (
    <div className="wsp-cmd">
      <code className="wsp-cmd__text">{command}</code>
      <button
        type="button"
        className="wsp-cmd__copy"
        aria-label={label}
        title={label}
        data-done={done ? 'true' : undefined}
        onClick={copy}
      >
        <Glyph size={14} strokeWidth={2} aria-hidden />
      </button>
    </div>
  )
}

// ── Compact segmented control ──────────────────────────────────────────────

export interface SegOption<V extends string> {
  /** The value reported to onChange. */
  value: V
  /** The word; always the accessible name and the tooltip. */
  label: string
  /** A 14 px glyph; with labels="auto" it stands in for the word under 480 px of pane. */
  icon?: LucideIcon
}

export interface SegProps<V extends string> {
  /** The radiogroup's accessible name ("View", "Page size"). */
  label: string
  /** The segments, left to right. */
  options: readonly SegOption<V>[]
  /** The selected value. */
  value: V
  /** Called with the new value on click or arrow key (selection follows focus). */
  onChange: (value: V) => void
  /** 'sm' is 20 px tall (the browser footer); default 22. */
  size?: 'md' | 'sm'
  /** 'auto' shows glyphs instead of words under 480 px of pane; default words only. */
  labels?: 'words' | 'auto'
}

/**
 * The compact segmented control, a radiogroup with one tab stop. Arrow keys
 * move and select, Home and End go to the ends, both wrap.
 */
export function Seg<V extends string>({
  label,
  options,
  value,
  onChange,
  size = 'md',
  labels = 'words',
}: SegProps<V>) {
  const buttons = useRef<(HTMLButtonElement | null)[]>([])
  const selected = options.findIndex((o) => o.value === value)
  const stop = selected === -1 ? 0 : selected

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const last = options.length - 1
    // From the focused segment, which is the selected one unless the owner
    // has not applied the last change yet.
    const focused = buttons.current.indexOf(event.target as HTMLButtonElement)
    const from = focused === -1 ? stop : focused
    let next: number
    switch (event.key) {
      case 'ArrowRight':
      case 'ArrowDown':
        next = from === last ? 0 : from + 1
        break
      case 'ArrowLeft':
      case 'ArrowUp':
        next = from === 0 ? last : from - 1
        break
      case 'Home':
        next = 0
        break
      case 'End':
        next = last
        break
      default:
        return
    }
    const target = options[next]
    if (!target) return
    event.preventDefault()
    buttons.current[next]?.focus()
    if (next !== selected) onChange(target.value)
  }

  return (
    <div
      className="wsp-seg"
      role="radiogroup"
      aria-label={label}
      data-size={size === 'sm' ? 'sm' : undefined}
      data-labels={labels === 'auto' ? 'auto' : undefined}
      onKeyDown={onKeyDown}
    >
      {options.map((option, index) => {
        const Icon = option.icon
        const checked = index === selected
        return (
          <button
            key={option.value}
            ref={(el) => {
              buttons.current[index] = el
            }}
            type="button"
            role="radio"
            aria-checked={checked}
            tabIndex={index === stop ? 0 : -1}
            title={option.label}
            onClick={() => {
              if (!checked) onChange(option.value)
            }}
          >
            {Icon ? <Icon size={14} strokeWidth={1.75} aria-hidden /> : null}
            <span>{option.label}</span>
          </button>
        )
      })}
    </div>
  )
}
