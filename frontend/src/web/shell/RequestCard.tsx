import { ArrowUpRight, ShieldAlert } from 'lucide-react'
import {
  Children,
  isValidElement,
  useCallback,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ComponentProps,
  type ReactElement,
  type ReactNode,
} from 'react'
import { Link } from 'react-router'
import { t } from '@/i18n'
import '@/i18n/en/webShell'
import { cn } from '@/lib/utils'
import '@/web/styles/request.css'
import { heldPresses, holdAnswers } from './answer-hold'
import { WHO, type RequestSentence } from './request-words'
import { sessionKeyToPath } from './session-url'

/**
 * One request that waits for the owner (a tool's call, a coding agent's question,
 * a trade), without a surface of its own: the chat's composer, the approval tray
 * and the Inbox put it on theirs. A hairline parts two of them (request.css).
 */
export function RequestCard({
  icon,
  title,
  aside,
  className,
  children,
  ...props
}: Omit<ComponentProps<'li'>, 'title'> & {
  icon?: ReactNode
  title: ReactNode
  /** Beside the title: a link, a sum. */
  aside?: ReactNode
}) {
  return (
    <li className={cn('req', className)} {...props}>
      <CardMoves />
      <div className="req-head">
        <span aria-hidden className="req-mark">
          {icon ?? <ShieldAlert />}
        </span>
        <div className="req-title">{title}</div>
        {aside}
      </div>
      {children}
    </li>
  )
}

/**
 * Holds the answers (answer-hold.ts) when a card comes or goes, or its size changes:
 * what it shows, or how wide it is. The answers of its neighbours move with it.
 */
function CardMoves() {
  const at = useRef<HTMLSpanElement>(null)
  useLayoutEffect(() => {
    holdAnswers()
    const card = at.current?.parentElement
    const observer =
      card && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(holdAnswers) : null
    if (card) observer?.observe(card)
    return () => {
      observer?.disconnect()
      holdAnswers()
    }
  }, [])
  return <span ref={at} hidden />
}

/** Who wants what, the name in bold. */
export function RequestTitle({ who, text }: RequestSentence) {
  const [before, ...after] = text.split(WHO)
  return (
    <p>
      {before}
      {after.length > 0 ? <bdi>{who}</bdi> : null}
      {after.join('')}
    </p>
  )
}

/**
 * A command that wraps at its spaces: a browser also breaks after a hyphen, which
 * would tear `-w` in two. One too short to wrap, or a whole script, stays plain text.
 */
export function CommandText({ text }: { text: string }) {
  if (text.length < 24 || text.length > 4000 || !text.includes('-')) return text
  return text.split(/(\s+)/).map((word, i) =>
    word.length <= 32 && word.includes('-') ? (
      <span key={i} className="whitespace-nowrap">
        {word}
      </span>
    ) : (
      word
    ),
  )
}

/** To the chat that asks, from anywhere else. */
export function RequestSession({ sessionKey, label }: { sessionKey: string; label: string }) {
  return (
    <Link to={sessionKeyToPath(sessionKey)} viewTransition className="req-link target">
      {label}
      <ArrowUpRight aria-hidden />
    </Link>
  )
}

/** The command's lines that show before it is opened (request.css cuts the sixth in half). */
const LINES = 5

/**
 * What the request is about. A long one is cut and says so in words, as a fade alone
 * does not show over empty lines; it opens in place.
 */
export function RequestCommand({ text, action }: { text: string; action?: ReactNode }) {
  const id = useId()
  const [lines, setLines] = useState(0)
  const [open, setOpen] = useState(false)
  const measure = useCallback((el: HTMLPreElement | null) => {
    if (!el) return
    const edges = trackScrollEdges(el)
    const count = () => {
      const line = parseFloat(getComputedStyle(el).lineHeight) || 24
      setLines(Math.round(el.scrollHeight / line))
    }
    count()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(count)
    observer?.observe(el)
    return () => {
      edges?.()
      observer?.disconnect()
    }
  }, [])
  return (
    <div className="req-cmd">
      <pre
        ref={measure}
        id={id}
        tabIndex={0}
        className="scroll-contained"
        data-copy={action ? '' : undefined}
        data-open={open || undefined}
      >
        <CommandText text={text} />
      </pre>
      {action}
      {lines > LINES ? (
        <button
          type="button"
          aria-expanded={open}
          aria-controls={id}
          onClick={() => setOpen(!open)}
          className="req-all target"
        >
          {open ? t('webShell.trayShowLess') : t('webShell.trayShowAll', { count: lines })}
        </button>
      ) : null}
    </div>
  )
}

/** From left to right, and from one row to the next: the order one sees. */
const IN_ROW = ['once', 'unlock', 'always', 'bypass', 'reason', 'deny']
const IN_COLUMNS = ['deny', 'once', 'reason', 'always', 'unlock', 'bypass']

/** The room, in rem, that so many answers need beside each other. */
const roomFor = (count: number) => (count <= 4 ? 31 : count === 5 ? 39 : 49)

/**
 * The answers: one row with room, else in columns so that none stands alone in its
 * row (request.css). Each child says with `data-act` which one it is, and they are in
 * the document in the order they are seen in, for Tab and for a screen reader.
 */
export function Decisions({ children, ...props }: ComponentProps<'div'>) {
  const at = useRef<HTMLDivElement>(null)
  const [row, setRow] = useState(false)
  const answers = Children.toArray(children).filter(
    (child): child is ReactElement<{ 'data-act'?: string }> => isValidElement(child),
  )
  const count = answers.length

  useLayoutEffect(() => {
    const el = at.current
    if (!el) return
    const measure = () => {
      const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
      setRow(el.clientWidth >= roomFor(count) * rem)
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [count])

  // React gives the focus back to an answer it moves in the document.
  useLayoutEffect(holdAnswers, [row, count])

  const order = row ? IN_ROW : IN_COLUMNS
  const place = (child: (typeof answers)[number]) => order.indexOf(child.props['data-act'] ?? '')
  return (
    <div
      ref={at}
      className="req-acts"
      data-count={count}
      data-row={row || undefined}
      {...heldPresses}
      {...props}
    >
      {answers.sort((a, b) => place(a) - place(b))}
    </div>
  )
}

/**
 * Marks which edges of a scroller hide content (`data-scroll-fade` = `start`,
 * `end` or `both`), so the stylesheet can fade them: requests cut off by a capped
 * height otherwise read as chopped at the bottom.
 */
export function trackScrollEdges(el: HTMLElement | null) {
  if (!el) return
  const update = () => {
    const before = el.scrollTop > 1
    const after = el.scrollHeight - el.clientHeight - el.scrollTop > 1
    const edge = before && after ? 'both' : before ? 'start' : after ? 'end' : null
    if (edge) el.dataset.scrollFade = edge
    else delete el.dataset.scrollFade
  }
  update()
  el.addEventListener('scroll', update, { passive: true })
  // The body's own box stops changing once it is capped, so watch the cards
  // too (an error line, a card added or resolved).
  const resize = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(update)
  const watch = () => {
    resize?.disconnect()
    resize?.observe(el)
    for (const child of el.children) resize?.observe(child)
  }
  watch()
  const mutations = new MutationObserver(watch)
  mutations.observe(el, { childList: true })
  return () => {
    el.removeEventListener('scroll', update)
    resize?.disconnect()
    mutations.disconnect()
  }
}
