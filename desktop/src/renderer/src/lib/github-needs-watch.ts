/**
 * Reads the GitHub tickets that need the owner with the reader the web console
 * uses, and notifies about the ones that are new. Loaded by `github-needs.ts`.
 *
 * New means: it was not in the list before, or for another reason, and the list
 * before came from the same gateway. The first list of a gateway is only noted, so
 * neither a start of the app nor a new connection announces what waited already.
 */
import { useAttentionReads } from '@/lib/attention-reads'
import { hasReadyChange } from '@/lib/attention-inbox'
import { threadName } from '@/lib/github/logic'
import { spelled } from '@/lib/github/marks'
import { waitingText } from '@/lib/github/words'
import type { WorkStatusResult, WorkTicket } from '@/lib/protocol/work.generated'
import { useWaitingTickets } from '@/lib/waiting-tickets'
import { bindWaitingTickets, loadWaitingTickets } from '@/lib/waiting-tickets-sync'
import { t } from '~/i18n'
import {
  offersGitHub,
  shownTicket,
  ticketTarget,
  useGitHubNeeds,
  type NeedsRpc,
} from '~/lib/github-needs'
import { notify } from '~/lib/notifications/dispatch'
import { useNotifyCenter } from '~/stores/notify-center'
import { useSettings } from '~/stores/settings'

/** The list as it was last read. */
interface Known {
  /** The gateway that listed it, by `gatewayOf`; null when it did not say. */
  gateway: string | null
  /** Why each ticket waits, by its id. */
  reasons: ReadonlyMap<string, string>
  /** The gateway had more than it listed: the others were opened before this. */
  listedFrom: number | null
}

/**
 * What tells one gateway from another. The address alone does not, the repository and
 * the agent's account do. Without a repository it cannot be told.
 */
function gatewayOf(url: string, { repo, accountLogin }: WorkStatusResult): string | null {
  return repo ? JSON.stringify([url, repo.toLowerCase(), accountLogin ?? null]) : null
}

/** One reason to need the owner: a run after another, or another version, is a new one. */
const reasonOf = (ticket: WorkTicket): string =>
  JSON.stringify([
    ticket.attempt,
    ticket.stageReason ?? null,
    hasReadyChange(ticket) ? ticket.change?.attempt : null,
  ])

function isNew(before: Known, ticket: WorkTicket): boolean {
  const reason = before.reasons.get(ticket.ticketId)
  if (reason !== undefined) return reason !== reasonOf(ticket)
  // One that moved up into the list may have waited all along.
  return before.listedFrom === null || ticket.createdAt > before.listedFrom
}

function noted(
  before: Known | null,
  tickets: readonly WorkTicket[],
  more: boolean,
): Omit<Known, 'gateway'> {
  const listed = tickets.map((ticket) => [ticket.ticketId, reasonOf(ticket)] as const)
  if (!more) return { reasons: new Map(listed), listedFrom: null }
  // A ticket that is missing from part of a list may still wait.
  return {
    reasons: new Map([...(before?.reasons ?? []), ...listed]),
    listedFrom: Math.min(...tickets.map((ticket) => ticket.createdAt)),
  }
}

/** The most of a ticket's title that a notification shows. */
const TITLE_MAX = 100
/** Tickets a notification about several of them names. */
const NAMED = 3

/** At most *max* characters of *text*, and never half of one. */
function cut(text: string, max: number): string {
  const characters = [...text]
  if (characters.length <= max) return text
  return `${characters
    .slice(0, max - 1)
    .join('')
    .trimEnd()}…`
}

const nameOf = (ticket: WorkTicket) => threadName(spelled(ticket.repo), ticket.number)

/**
 * One notification for all that is new in one read. What it is comes first, in the
 * app's own words. The title is anybody's text: last, in quotes, cut, with a mark for
 * each character that hides.
 */
function announce(tickets: readonly WorkTicket[]): void {
  const [first] = tickets
  if (!first) return
  const { preview } = useSettings.getState().settings.notifications
  if (tickets.length > 1) {
    const names = tickets.slice(0, NAMED).map(nameOf).join(', ')
    const rest = tickets.length - NAMED
    void notify({
      kind: 'approval',
      title: t('notify.tickets.title').replace('{count}', String(tickets.length)),
      subtitle: !preview
        ? undefined
        : rest > 0
          ? t('notify.tickets.rest').replace('{names}', names).replace('{count}', String(rest))
          : names,
      target: { type: 'github' },
    })
    return
  }
  const title = spelled(first.title).trim()
  void notify({
    kind: 'approval',
    title: t('notify.ticket.title'),
    subtitle: preview ? `${nameOf(first)} · ${waitingText(shownTicket(first))}` : undefined,
    body: preview && title ? `“${cut(title, TITLE_MAX)}”` : undefined,
    target: ticketTarget(first),
  })
}

/** Called on a hello, whose list it reads at once. Returns the disposer. */
export function watchGitHubNeeds(rpc: NeedsRpc): () => void {
  /** Counts what begins or ends one: what was asked before says nothing after it. */
  let connection = 0
  let known: Known | null = null

  const forget = () => {
    known = null
    useNotifyCenter.getState().dropTickets()
  }

  /**
   * Which gateway this connection leads to. What is known of another one is forgotten,
   * and in doubt it is another one: that costs a notification at most.
   */
  const identify = async (): Promise<string | null> => {
    const on = connection
    const status = await rpc.call<WorkStatusResult>('work.status').catch(() => null)
    if (on !== connection) return null
    if (status) useGitHubNeeds.setState({ changes: status.change.reason !== 'not_available' })
    const gateway = status && gatewayOf(rpc.currentUrl, status)
    if (known && (gateway === null || known.gateway !== gateway)) forget()
    return gateway
  }

  let identified: Promise<string | null> = Promise.resolve(null)

  /** A list was read. */
  const compare = async () => {
    const { tickets, more } = useWaitingTickets.getState()
    const on = connection
    const gateway = await identified
    // Read on a connection that is over: the next one reads again.
    if (on !== connection) return
    const before = known
    known = { gateway, ...noted(before, tickets, more) }
    if (before) announce(tickets.filter((ticket) => isNew(before, ticket)))
  }

  const connected = () => {
    connection += 1
    if (offersGitHub(rpc)) identified = identify()
    else forget()
  }

  const offs = [
    rpc.on('_hello', connected),
    rpc.on('_state', (state) => {
      if (state !== 'connected') connection += 1
    }),
    useAttentionReads.subscribe(({ github }, { github: before }) => {
      if (github !== before && github && !github.failed) void compare()
    }),
    bindWaitingTickets(rpc, () => offersGitHub(rpc)),
  ]
  connected()
  if (offersGitHub(rpc)) void loadWaitingTickets(rpc, true)
  return () => {
    for (const off of offs) off()
  }
}
