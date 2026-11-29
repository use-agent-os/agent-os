import {
  useQuery,
  useQueryClient,
  type Query,
  type QueryClient,
  type UseQueryResult,
} from '@tanstack/react-query'
import { useEffect } from 'react'
import { useRpc } from '@/app/providers'
import {
  DOWNLOAD_METHOD,
  FILES_QUERY_ROOT,
  LIST_METHOD,
  normalizeListing,
  normalizeRead,
  normalizeTicket,
  READ_METHOD,
  type Listing,
  type ReadResult,
  type TicketResult,
} from './workspace-files'

// The query hooks of a workspace file browser, keyed by agent: every request
// carries `agentId` and every cached result sits under it, so two agents'
// workspaces never share an entry. No UI and no copy.

/** The cache key of one folder's listing. `''` is the root. */
export function listingKey(agentId: string, path: string) {
  return [FILES_QUERY_ROOT, agentId, 'list', path] as const
}

/** The cache key of one file's text. */
export function readKey(agentId: string, path: string | null) {
  return [FILES_QUERY_ROOT, agentId, 'read', path] as const
}

/** The cache key of one file's download ticket. */
export function ticketKey(agentId: string, path: string | null) {
  return [FILES_QUERY_ROOT, agentId, 'ticket', path] as const
}

/**
 * Drop everything cached for one agent's workspace (listings, reads,
 * tickets) and refetch what is on screen: after the agent wrote a file, or a
 * Refresh.
 */
export function invalidateWorkspace(queryClient: QueryClient, agentId: string): Promise<void> {
  return queryClient.invalidateQueries({ queryKey: [FILES_QUERY_ROOT, agentId] })
}

/** One directory of an agent's workspace. `''` is the root. */
export function useListing(agentId: string, path: string, enabled = true): UseQueryResult<Listing> {
  const rpc = useRpc()
  return useQuery<Listing>({
    queryKey: listingKey(agentId, path),
    queryFn: async () => {
      await rpc.waitForConnection()
      return normalizeListing(await rpc.call<unknown>(LIST_METHOD, { path, agentId }), path)
    },
    enabled,
    retry: false,
    staleTime: 15_000,
  })
}

/** A file's text, or the reason there is none (`binary`, `download`). */
export function useFileText(
  agentId: string,
  path: string | null,
  enabled: boolean,
): UseQueryResult<ReadResult> {
  const rpc = useRpc()
  return useQuery<ReadResult>({
    queryKey: readKey(agentId, path),
    queryFn: async () => {
      await rpc.waitForConnection()
      return normalizeRead(await rpc.call<unknown>(READ_METHOD, { path, agentId }), path ?? '')
    },
    enabled: enabled && path !== null,
    retry: false,
    staleTime: 15_000,
    // A megabyte of text per file is not worth keeping once another is open.
    gcTime: 30_000,
  })
}

/** How long a ticket is reused: under the gateway's five-minute lifetime. */
const TICKET_STALE_MS = 4 * 60_000

/** Ask the gateway for a new ticket: a short-lived URL bound to this connection. */
export async function mintTicket(
  rpc: ReturnType<typeof useRpc>,
  agentId: string,
  path: string,
): Promise<TicketResult> {
  await rpc.waitForConnection()
  const ticket = normalizeTicket(await rpc.call<unknown>(DOWNLOAD_METHOD, { path, agentId }))
  if (!ticket) throw new Error('The gateway returned no download URL')
  return ticket
}

const isTicketQuery = (query: Query): boolean =>
  query.queryKey[0] === FILES_QUERY_ROOT && query.queryKey[2] === 'ticket'

/**
 * Tickets die with the connection that minted them. On a new gateway
 * connection, forget the tickets nobody is showing, and mark the ones on
 * screen stale without fetching them again: a picture or a PDF already drawn
 * needs no new ticket, but the next time one is asked for it must be minted.
 */
export function dropDeadTickets(queryClient: QueryClient): void {
  queryClient.removeQueries({ predicate: isTicketQuery, type: 'inactive' })
  void queryClient.invalidateQueries({
    predicate: isTicketQuery,
    type: 'active',
    refetchType: 'none',
  })
}

/** A short-lived URL for an image or a PDF, bound to this connection. */
export function useFileTicket(
  agentId: string,
  path: string | null,
  enabled: boolean,
): UseQueryResult<TicketResult> {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  // The query library's own "reconnect" is the network coming back, not the
  // gateway socket: follow the socket's hello instead.
  useEffect(() => rpc.on('_hello', () => dropDeadTickets(queryClient)), [rpc, queryClient])
  return useQuery<TicketResult>({
    queryKey: ticketKey(agentId, path),
    queryFn: () => mintTicket(rpc, agentId, path ?? ''),
    enabled: enabled && path !== null,
    retry: false,
    staleTime: TICKET_STALE_MS,
    gcTime: TICKET_STALE_MS,
    // A reconnect is a new connection: the old ticket died with the socket.
    refetchOnReconnect: true,
  })
}
