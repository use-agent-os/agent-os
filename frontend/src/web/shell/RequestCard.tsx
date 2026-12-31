import { ArrowUpRight, ShieldAlert } from 'lucide-react'
import {
  Children,
  Fragment,
  isValidElement,
  memo,
  useCallback,
  useId,
  useLayoutEffect,
  useMemo,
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
 * A long text in pieces: a browser shapes letters that join, as Arabic does, from the
 * start of their piece again for each line, and one of 100,000 took it 24 seconds. They
 * end behind a blank where there is one, so that a word does not break at a seam.
 */
export function inPieces(text: string): ReactNode {
  if (text.length <= 1000) return text
  return text.match(/[^]{0,999}\s|[^]{1,1000}/gu)!.map((piece, i) => (
    <Fragment key={i}>
      {piece}
      <wbr />
    </Fragment>
  ))
}

/**
 * A command that wraps at its spaces: a browser also breaks after a hyphen, which
 * would tear `-w` in two. One too short to wrap, or a whole script, stays plain text.
 */
export const CommandText = memo(function CommandText({ text }: { text: string }) {
  if (text.length > 4000) return inPieces(text)
  if (text.length < 24 || !text.includes('-')) return text
  return text.split(/(\s+)/).map((word, i) =>
    word.length <= 32 && word.includes('-') ? (
      <span key={i} className="whitespace-nowrap">
        {word}
      </span>
    ) : (
      word
    ),
  )
})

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
/** The characters that are in the page before it is opened: more take long to lay out. */
const DRAWN = 10_000

/** What a button that opens a part says of it, where it is not the command. */
const OF = {
  command: null,
  context: 'webShell.trayShowAllContext',
  warning: 'webShell.trayShowAllWarning',
} as const

/**
 * What the request is about. A long one is cut and says so in words, as a fade alone
 * does not show over empty lines; it opens in place.
 */
function Cut({
  length,
  action,
  part = 'command',
  end,
  children,
}: {
  /** How many characters there are. */
  length: number
  action?: ReactNode
  /** Below the command and smaller: its folder and its variables, or the gate's warning. */
  part?: keyof typeof OF
  /** Below the button until it is opened: the end, where that has to stay in sight. */
  end?: string
  /** What is drawn of it, all or the first part. */
  children: (all: boolean) => ReactNode
}) {
  const id = useId()
  const [{ high, lines }, setSize] = useState({ high: 0, lines: 0 })
  const [open, setOpen] = useState(false)
  const measure = useCallback((el: HTMLPreElement | null) => {
    if (!el) return
    const edges = trackScrollEdges(el)
    const count = () => {
      const line = parseFloat(getComputedStyle(el).lineHeight) || 24
      const high = Math.round(el.scrollHeight / line)
      // A line with a button in it is higher than the others, so these are counted.
      const rows = (e: Element) => {
        const tops = [...e.getClientRects()].map((r) => r.top).sort((a, b) => a - b)
        return tops.filter((top, i) => i === 0 || top - tops[i - 1]! > line / 2).length || 1
      }
      const texts = [...el.querySelectorAll('.req-line > span')]
      const lines = texts.reduce((sum, e) => sum + rows(e), 0) || high
      setSize((was) => (was.high === high && was.lines === lines ? was : { high, lines }))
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
  const partly = length > DRAWN
  const cut = partly || high > LINES
  // The lines of what is not drawn are not known, its characters are.
  const all = partly
    ? t('webShell.trayShowAllLong', { count: length.toLocaleString('en-US') })
    : t('webShell.trayShowAll', { count: lines })
  return (
    <div
      role={part === 'warning' ? 'note' : undefined}
      className={cn('req-cmd', part !== 'command' && `req-${part}`)}
    >
      <pre
        ref={measure}
        id={id}
        // A stop for Tab, except for a line or two that cannot scroll.
        tabIndex={part === 'context' && !cut ? undefined : 0}
        className="scroll-contained"
        data-copy={action ? '' : undefined}
        data-open={open || undefined}
      >
        {children(open || !partly)}
      </pre>
      {action}
      {cut ? (
        <button
          type="button"
          aria-expanded={open}
          aria-controls={id}
          aria-label={open || !OF[part] ? undefined : t(OF[part], { all })}
          onClick={() => setOpen(!open)}
          className="req-all target"
        >
          {open ? t('webShell.trayShowLess') : all}
        </button>
      ) : null}
      {end && !open ? <p>{end}</p> : null}
    </div>
  )
}

/** The place at or before `at` where a text can be cut: not in an emoji, never in a pair. */
function seam(text: string, at: number): number {
  const pair = text.codePointAt(at - 1)! > 0xffff ? at - 1 : at
  // Older browsers do not have it, and a card without answers is worse than half an emoji.
  if (!('Segmenter' in Intl)) return pair
  const { index } = new Intl.Segmenter().segment(text).containing(at)!
  // One letter may have thousands of accents, and is cut all the same.
  return at - index <= 100 ? index : pair
}

/** The first `max` characters at most, with a sign that there is more. */
const firstPart = (text: string, max: number): string =>
  text.length > max ? `${text.slice(0, seam(text, max))}…` : text

/** The command itself. Copy, its `action`, gives it as it is. */
export function RequestCommand({ text, action }: { text: string; action?: ReactNode }) {
  const { drawn, first } = useMemo(() => {
    const drawn = drawCommand(text)
    return { drawn, first: firstPart(drawn, DRAWN) }
  }, [text])
  return (
    <Cut length={drawn.length} action={action}>
      {(all) => <CommandText text={all ? drawn : first} />}
    </Cut>
  )
}

/** The characters of a long warning's end that stay in sight, or a few more. */
const END = 300

/**
 * What the gate warns of. A warning mixes the gate's words with text an agent chose, in
 * either order, so neither its beginning nor its end is ever out of sight: the files of
 * a patch come after what the gate says, the price of a flow after a name that holds the
 * agent's own settings.
 */
export const RequestWarning = memo(function RequestWarning({ text }: { text: string }) {
  if (text.length <= DRAWN) {
    return (
      <p role="note" className="req-warning">
        {inPieces(text)}
      </p>
    )
  }
  const last = text.length - END
  // From the start of a word, if one starts near.
  const blank = text.slice(last - 100, last).search(/\s\S*$/)
  const from = blank < 0 ? seam(text, last) : last - 100 + blank + 1
  return (
    <Cut length={text.length} part="warning" end={`…${text.slice(from)}`}>
      {(all) => <CommandText text={all ? text : firstPart(text, Math.min(DRAWN, from))} />}
    </Cut>
  )
})

/**
 * The folder and the variables. Each is an element of its own whose wrapped lines are
 * indented, so none of them starts where a name starts.
 */
export const RequestContext = memo(function RequestContext({ lines }: { lines: ContextLine[] }) {
  const { length, first } = useMemo(() => {
    let length = 0
    let ends = false
    const first: ContextLine[] = []
    for (const line of lines) {
      const room = DRAWN - length
      if (room > 0) {
        const text = line.masked ? line.text : firstPart(line.text, room)
        ends = text !== line.text
        first.push({ ...line, text })
      }
      length += (line.masked ?? line).text.length
    }
    // Cut between two of them, no line shows by its end that there is more.
    if (first.length < lines.length && !ends) first.push({ text: '…' })
    return { length, first }
  }, [lines])
  return (
    <Cut length={length} part="context">
      {(all) => (all ? lines : first).map((line, i) => <OneLine key={i} {...line} />)}
    </Cut>
  )
})

const OneLine = memo(function OneLine({ text, masked }: ContextLine) {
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
})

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
