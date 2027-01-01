/**
 * Reads the GitHub tickets that need the owner with the reader the web console
 * uses, and notifies about the ones that are new. Loaded by `github-needs.ts`.
 *
 * New means: it was not in the list before, or for another reason, and the list
 * before came from the same gateway. The first list of a gateway is only noted, so
 * neither a start of the app nor a new connection announces what waited already.
 *
 * A hold of changes that only the owner can end is one notification, however many
 * tickets wait for it.
 */
import { useAttentionReads } from '@/lib/attention-reads'
import { hasReadyChange } from '@/lib/attention-inbox'
import { threadName } from '@/lib/github/logic'
import { spelled } from '@/lib/github/marks'
import { heldLabel, heldLine } from '@/lib/github/waiting'
import { waitingText } from '@/lib/github/words'
import type { WorkStatusResult, WorkTicket } from '@/lib/protocol/work.generated'
import { useWaitingTickets, type HeldChanges } from '@/lib/waiting-tickets'
import { bindWaitingTickets, loadWaitingTickets } from '@/lib/waiting-tickets-sync'
import { sameGateway } from '~/app/gateway-cache'
import { t } from '~/i18n'
import {
  offersGitHub,
  shownTicket,
  ticketTarget,
  useGitHubNeeds,
  type NeedsRpc,
} from '~/lib/github-needs'
import { dismissTicketBanners, notify } from '~/lib/notifications/dispatch'
import { useNotifyCenter } from '~/stores/notify-center'
import { useSettings } from '~/stores/settings'

/** Which gateway answers, by its address and by what it says of itself. */
interface Gateway {
  url: string
  status: WorkStatusResult
}

/** Where something that is known was read. */
interface Origin {
  /** The connection it was read over. */
  connection: number
  /** The gateway that said it; null until it said which one it is. */
  gateway: Gateway | null
}

/** The list as it was last read. */
interface Known extends Origin {
  /** Why each ticket waits, by its id. */
  reasons: ReadonlyMap<string, string>
  /** The gateway had more than it listed: the others were opened before this. */
  listedFrom: number | null
}

/** Each ticket, with its attempt, that waited for a hold of changes, with the hold: {@link waitsOf}. */
interface KnownHeld extends Origin {
  waits: ReadonlySet<string>
}

/**
 * Whether the list that *before* gave is this gateway's as well. In doubt it is not,
 * which costs a notification at most: another address, and no repository to go by.
 */
const isSame = (before: Gateway | null, after: Gateway): boolean =>
  before !== null &&
  before.url === after.url &&
  !!after.status.repo &&
  sameGateway(before.status, after.status)

/**
 * One reason to need the owner. A run after another, or another version, is a new one,
 * and so is the same again later: a ticket that waits is written to only when it begins to.
 */
const reasonOf = (ticket: WorkTicket): string =>
  JSON.stringify([
    ticket.updatedAt,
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
): Pick<Known, 'reasons' | 'listedFrom'> {
  const listed = tickets.map((ticket) => [ticket.ticketId, reasonOf(ticket)] as const)
  if (!more) return { reasons: new Map(listed), listedFrom: null }
  // A ticket that is missing from part of a list may still wait.
  return {
    reasons: new Map([...(before?.reasons ?? []), ...listed]),
    listedFrom: Math.min(...tickets.map((ticket) => ticket.createdAt)),
  }
}

/**
 * What waits for a hold. The hold is new when nothing in it waited for the same one before:
 * after a restart the gateway holds nothing until it has looked at its machine, and then the
 * same tickets again. Each run raises the attempt, so a ticket that waits again after one is new.
 */
const waitsOf = (held: HeldChanges | null): string[] =>
  held ? held.tickets.map((it) => JSON.stringify([held.reason, it.ticketId, it.attempt])) : []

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

/** What would end the quotes around a title and go on in the app's words. */
const QUOTES = /["\u201c-\u201f\uff02]/g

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
  const title = spelled(first.title).replace(QUOTES, "'").trim()
  void notify({
    kind: 'approval',
    title: t('notify.ticket.title'),
    subtitle: preview ? `${nameOf(first)} · ${waitingText(shownTicket(first))}` : undefined,
    body: preview && title ? `“${cut(title, TITLE_MAX)}”` : undefined,
    target: ticketTarget(first),
  })
}

/** One notification for a hold, in the app's own words alone. */
function announceHeld(held: HeldChanges): void {
  const { preview } = useSettings.getState().settings.notifications
  void notify({
    kind: 'approval',
    title: heldLabel(held),
    subtitle: preview ? heldLine(held) : undefined,
    target: { type: 'github' },
  })
}

/** Called on a hello, whose list it reads at once. Returns the disposer. */
export function watchGitHubNeeds(rpc: NeedsRpc): () => void {
  /** Counts the hellos: what was asked before one says nothing after it. */
  let connection = 0
  let known: Known | null = null
  let knownHeld: KnownHeld | null = null
  let identified: Promise<Gateway | null> = Promise.resolve(null)
  /** The gateway was asked which one it is, and that failed. */
  let unanswered = false

  const forget = () => {
    known = null
    knownHeld = null
    useNotifyCenter.getState().dropTickets()
    dismissTicketBanners()
  }

  /**
   * Which gateway this connection leads to. What is known of another one is forgotten.
   * Null: it did not answer, so nothing is known of it, and nothing is forgotten.
   */
  const identify = async (): Promise<Gateway | null> => {
    const on = connection
    unanswered = false
    const status = await rpc.call<WorkStatusResult>('work.status').catch(() => null)
    if (on !== connection) return null
    if (!status) {
      unanswered = true
      return null
    }
    useGitHubNeeds.setState({ changes: status.change.reason !== 'not_available' })
    const gateway = { url: rpc.currentUrl, status }
    const before = [known, knownHeld].filter((each) => each !== null)
    if (before.some((each) => each.connection !== on && !isSame(each.gateway, gateway))) forget()
    return gateway
  }

  /** Where what was read just now is from; null where nothing can be told by it. */
  const origin = async (last: () => Origin | null): Promise<Origin | null> => {
    const on = connection
    // Once for each list that is read, so a gateway that cannot say it is not pressed.
    if (unanswered) identified = identify()
    const gateway = await identified
    // Read on a connection that is over: the next one reads again.
    if (on !== connection) return null
    // It is not known whose list that was. What waits is told once it is.
    const before = last()
    if (!gateway && before && before.connection !== on) return null
    return { connection: on, gateway }
  }

  /** A list was read. */
  const compare = async () => {
    const { tickets, more } = useWaitingTickets.getState()
    const from = await origin(() => known)
    if (!from) return
    const before = known
    known = { ...from, ...noted(before, tickets, more) }
    if (before) announce(tickets.filter((ticket) => isNew(before, ticket)))
  }

  /** What holds changes was read. */
  const compareHeld = async () => {
    const { held } = useWaitingTickets.getState()
    const from = await origin(() => knownHeld)
    if (!from) return
    const before = knownHeld
    const waits = waitsOf(held)
    knownHeld = { ...from, waits: new Set([...(before?.waits ?? []), ...waits]) }
    if (before && held && !waits.some((wait) => before.waits.has(wait))) announceHeld(held)
  }

  const connected = () => {
    connection += 1
    if (offersGitHub(rpc)) identified = identify()
    else forget()
  }

  const offs = [
    rpc.on('_hello', connected),
    useAttentionReads.subscribe(({ github, held }, before) => {
      if (github !== before.github && github && !github.failed) void compare()
      if (held !== before.held && held && !held.failed) void compareHeld()
    }),
    bindWaitingTickets(rpc, () => offersGitHub(rpc)),
  ]
  connected()
  if (offersGitHub(rpc)) void loadWaitingTickets(rpc, true)
  return () => {
    for (const off of offs) off()
  }
}
