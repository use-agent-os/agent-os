import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useState } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webChat'
import { apiUrl, gatewayHttpReachable } from '@/lib/api-origin'
import { authenticatedHeaders } from '@/lib/http-auth'
import {
  approvalMonitor,
  browserPermissionChoice,
  configuredPermissionMode,
  permissionModeOf,
  setBrowserPermissionChoice,
  useApprovals,
  type PermissionChoice,
  type PermissionMode,
} from '@/services/approval-monitor'
import { findSessionUsage, normalizeSessionUsage, type SessionUsage } from '@/views/chat/logic'

// The composer's capability state, read and written through the same RPCs and
// endpoints the previous console used (plan.mode.*, /api/elevated-mode,
// config.patch.safe for the Pilot Router, usage.status for the readout).

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

export function usePlanMode(sessionKey: string) {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ['plan.mode.get', sessionKey],
    queryFn: async () => {
      await rpc.waitForConnection()
      const res = await rpc.call<{ planMode?: boolean }>('plan.mode.get', { key: sessionKey })
      return Boolean(res?.planMode)
    },
    enabled: Boolean(sessionKey),
    retry: false,
  })
  const set = useCallback(
    async (on: boolean) => {
      try {
        await rpc.call('plan.mode.set', { key: sessionKey, mode: on ? 'on' : 'off' })
      } catch (e) {
        toast.error(errorMessage(e))
      }
      await queryClient.invalidateQueries({ queryKey: ['plan.mode.get', sessionKey] })
    },
    [rpc, sessionKey, queryClient],
  )
  return { on: query.data ?? false, set }
}

interface ConfigGet {
  permissions?: { mode?: string | null; default_mode?: string }
  agentos_router?: { enabled?: boolean }
  llm?: { model?: string }
}

export function useChatConfig() {
  const rpc = useRpc()
  return useQuery({
    queryKey: ['config.get', 'chat-composer'],
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<ConfigGet>('config.get')
    },
    retry: false,
    staleTime: 30_000,
  })
}

/**
 * The label of an unpinned route: the Pilot Router when it is on, else the
 * configured model it falls back to (the router label until the config is
 * known).
 */
export function useUnpinnedRoute(): string {
  const config = useChatConfig()
  if (!config.data || config.data.agentos_router?.enabled) return t('webChat.routeAuto')
  const model = String(config.data.llm?.model ?? '')
  return model ? t('webChat.routeDefault', { model }) : t('webChat.routeDefaultUnknown')
}

export function usePilotRouter() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const config = useChatConfig()
  const [pending, setPending] = useState<boolean | null>(null)
  const enabled = pending ?? Boolean(config.data?.agentos_router?.enabled)
  const set = useCallback(
    async (next: boolean) => {
      setPending(next)
      try {
        await rpc.call('config.patch.safe', {
          patches: {
            'agentos_router.enabled': next,
            'agentos_router.rollout_phase': next ? 'full' : 'observe',
          },
        })
        await queryClient.invalidateQueries({ queryKey: ['config.get'] })
      } catch (e) {
        toast.error(errorMessage(e))
      } finally {
        setPending(null)
      }
    },
    [rpc, queryClient],
  )
  return { enabled, set }
}

/**
 * The permission mode of this browser's chats: `choice` is what was picked
 * here (`default` follows the setting), `inherited` the mode the setting
 * gives, `effective` the one in force. `set` stores the choice and tells the
 * gateway (POST /api/elevated-mode, `permissionMode`).
 */
export function usePermissionMode(sessionKey: string) {
  const choice: PermissionChoice =
    permissionModeOf(useApprovals((s) => s.elevatedMode)) || 'default'
  const config = useChatConfig()
  const inherited: PermissionMode | '' = config.data
    ? configuredPermissionMode(config.data.permissions)
    : ''
  const [refused, setUnavailable] = useState(false)
  // The switch is an HTTP call, which reaches only the gateway that served
  // this page (the console's CSP); on another gateway it cannot be set here.
  const otherGateway = !gatewayHttpReachable()
  const unavailable = refused || otherGateway
  const effective: PermissionMode | '' = choice === 'default' ? inherited : choice
  const set = useCallback(
    async (next: PermissionChoice) => {
      const previous = browserPermissionChoice()
      const permissionMode = setBrowserPermissionChoice(next)
      try {
        const url = apiUrl('/api/elevated-mode')
        const resp = await fetch(url, {
          method: 'POST',
          headers: authenticatedHeaders(url, { 'Content-Type': 'application/json' }),
          credentials: 'same-origin',
          body: JSON.stringify({ sessionKey, permissionMode }),
        })
        if (resp.status === 403) {
          setUnavailable(true)
          setBrowserPermissionChoice('default')
          return
        }
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
        const payload = (await resp.json().catch(() => ({}))) as { resolvedPending?: unknown }
        if (payload?.resolvedPending) void approvalMonitor.pollNow()
      } catch (e) {
        // The gateway did not take it: do not show a mode that is not in force.
        setBrowserPermissionChoice(previous)
        toast.error(errorMessage(e))
      }
    },
    [sessionKey],
  )
  return { choice, inherited, effective, unavailable, otherGateway, set }
}

/** The cache key of a session's usage totals (refreshed when a run settles). */
export function sessionUsageQueryKey(sessionKey: string) {
  return ['usage.status', sessionKey] as const
}

export function useSessionUsage(sessionKey: string) {
  const rpc = useRpc()
  return useQuery<SessionUsage | null>({
    queryKey: sessionUsageQueryKey(sessionKey),
    queryFn: async () => {
      await rpc.waitForConnection()
      const usage = await rpc.call<{ sessions?: never[] }>('usage.status', { sessionKey })
      const row = findSessionUsage(usage?.sessions, sessionKey)
      return row ? normalizeSessionUsage(row) : null
    },
    enabled: Boolean(sessionKey),
    retry: false,
  })
}
