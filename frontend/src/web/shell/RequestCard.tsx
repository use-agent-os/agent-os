import { ArrowUpRight, ShieldAlert } from 'lucide-react'
import { Children, type ComponentProps, type ReactNode } from 'react'
import { Link } from 'react-router'
import { cn } from '@/lib/utils'
import '@/web/styles/request.css'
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

/**
 * The answers: one row with room, else in columns so that none stands alone in its
 * row. Each child names its place there with `data-act`.
 */
export function Decisions({ children, ...props }: ComponentProps<'div'>) {
  return (
    <div className="req-acts" data-count={Children.toArray(children).length} {...props}>
      {children}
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
