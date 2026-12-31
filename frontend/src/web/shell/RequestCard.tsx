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
import { answerRow } from './answer-press'
import { drawCommand } from './drawn-text'
import { WHO, type ContextLine, type RequestSentence } from './request-words'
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

/** The lines that show before it is opened (request.css cuts the sixth in half). */
const LINES = 5

/**
 * What the request is about. A long one is cut and says so in words, as a fade alone
 * does not show over empty lines; it opens in place.
 */
function Cut({
  action,
  context = false,
  children,
}: {
  action?: ReactNode
  /** Its folder and its variables, below it and smaller. */
  context?: boolean
  children: ReactNode
}) {
  const id = useId()
  const [{ cut, lines }, setSize] = useState({ cut: false, lines: 0 })
  const [open, setOpen] = useState(false)
  const measure = useCallback((el: HTMLPreElement | null) => {
    if (!el) return
    const edges = trackScrollEdges(el)
    const count = () => {
      const line = parseFloat(getComputedStyle(el).lineHeight) || 24
      const high = Math.round(el.scrollHeight / line)
      // A line with a button in it is higher than the others, so these are counted.
      const tops = (e: Element) => new Set([...e.getClientRects()].map((r) => Math.round(r.top)))
      const texts = [...el.querySelectorAll('.req-line > span')]
      const lines = texts.reduce((sum, e) => sum + (tops(e).size || 1), 0) || high
      setSize((was) =>
        was.cut === high > LINES && was.lines === lines ? was : { cut: high > LINES, lines },
      )
    }
    count()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(count)
    observer?.observe(el)
    // Cut, its own size stays when a value in it is shown.
    const mutations = new MutationObserver(count)
    mutations.observe(el, { childList: true, characterData: true, subtree: true })
    return () => {
      edges?.()
      observer?.disconnect()
      mutations.disconnect()
    }
  }, [])
  return (
    <div className={cn('req-cmd', context && 'req-context')}>
      <pre
        ref={measure}
        id={id}
        // A stop for Tab, except for a line or two that cannot scroll.
        tabIndex={context && !cut ? undefined : 0}
        className="scroll-contained"
        data-copy={action ? '' : undefined}
        data-open={open || undefined}
      >
        {children}
      </pre>
      {action}
      {cut ? (
        <button
          type="button"
          aria-expanded={open}
          aria-controls={id}
          aria-label={
            context && !open ? t('webShell.trayShowAllContext', { count: lines }) : undefined
          }
          onClick={() => setOpen(!open)}
          className="req-all target"
        >
          {open ? t('webShell.trayShowLess') : t('webShell.trayShowAll', { count: lines })}
        </button>
      ) : null}
    </div>
  )
}

/** The command itself. Copy, its `action`, gives it as it is. */
export function RequestCommand({ text, action }: { text: string; action?: ReactNode }) {
  return (
    <Cut action={action}>
      <CommandText text={drawCommand(text)} />
    </Cut>
  )
}

/**
 * The folder and the variables. Each is an element of its own whose wrapped lines are
 * indented, so none of them starts where a name starts.
 */
export function RequestContext({ lines }: { lines: ContextLine[] }) {
  return (
    <Cut context>
      {lines.map((line, i) => (
        <OneLine key={`${i} ${line.text}`} {...line} />
      ))}
    </Cut>
  )
}

function OneLine({ text, masked }: ContextLine) {
  const [shown, setShown] = useState(false)
  return (
    <span className="req-line">
      <span>
        <CommandText text={masked && !shown ? masked.text : text} />
      </span>
      {masked ? (
        <>
          {' '}
          <button
            type="button"
            aria-label={t(shown ? 'webShell.askedHideValue' : 'webShell.askedShowValue', {
              name: masked.name,
            })}
            onClick={() => setShown(!shown)}
            className="req-show target"
          >
            {t(shown ? 'webShell.askedHide' : 'webShell.askedShow')}
          </button>
        </>
      ) : null}
    </span>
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
 * the document in the order they are seen in, for Tab and for a screen reader. React
 * gives the focus back to one it moves. Which presses they take: answer-press.ts.
 */
export function Decisions({ children, ...props }: ComponentProps<'div'>) {
  const at = useRef<HTMLDivElement>(null)
  const keep = useCallback((el: HTMLDivElement | null) => {
    at.current = el
    return answerRow(el)
  }, [])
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

  const order = row ? IN_ROW : IN_COLUMNS
  const place = (child: (typeof answers)[number]) => order.indexOf(child.props['data-act'] ?? '')
  return (
    <div ref={keep} className="req-acts" data-count={count} data-row={row || undefined} {...props}>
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
