import { useCallback, useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AnimatePresence } from 'motion/react'
import { toast } from 'sonner'
import { ModalShell } from '@/components/ModalShell'
import { Button } from '@/components/ui/button'
import { useRpc } from '@/app/providers'
import { apiUrl } from '@/lib/api-origin'
import { authenticatedHeaders } from '@/lib/http-auth'
import {
  approvalMonitor,
  configuredPermissionMode,
  permissionModeOf,
  setBrowserPermissionChoice,
  useApprovals,
  type PermissionChoice,
  type PermissionMode,
} from '@/services/approval-monitor'
import {
  permissionBypassWarning,
  permissionChoiceLabel,
  permissionChoiceOptions,
} from '@/views/approvals/logic'
import { routerFxLoadPref, routerFxSavePref, type RouterFxPref } from './transcript/routerFx'
import { PermissionModePills } from './PermissionModePills'
import { findSessionUsage, normalizeSessionUsage, type SessionUsage } from './logic'
import { t } from '@/i18n'
import '@/i18n/en/chat'

// config.get carries the router feature state + the configured permission mode.
interface ConfigGetResponse {
  agentos_router?: { enabled?: boolean; rollout_phase?: string }
  permissions?: { mode?: string | null; default_mode?: string }
}

// usage.status carries per-session token totals.
interface UsageStatusResponse {
  sessions?: import('./logic').UsageRow[]
}

function tokens(n: number): string {
  return n.toLocaleString()
}

// The composer settings toolbar (markup bindings).
// Owns the permission-mode pills, the Pilot Router toggle, and a per-session
// usage readout. This browser's choice of mode lives in the shared store
// (services/approval-monitor.ts), the one source every chat send reads.
export function Toolbar({
  sessionKey,
  routerFxEnabled,
  onRouterFxToggle,
  showVisualEffects = true,
}: {
  sessionKey: string
  // The LIVE `_routerFx.enabled` from the stream controller, used to reflect the
  // toggle on mount. Optional so the component renders
  // standalone (tests) — then the initial state is hydrated from localStorage.
  routerFxEnabled?: boolean
  // The controller's `setRouterFxEnabled` — mutates the live pref object the
  // engine reads AND persists it. When omitted (tests /
  // no controller), the toggle persists locally via `routerFxSavePref`, matching
  // legacy `_routerFxSavePref` exactly.
  onRouterFxToggle?: (enabled: boolean) => void
  // Hosts that never run the router-fx strip (the desktop app) leave the
  // Visual effects row out: a switch with nothing behind it.
  showVisualEffects?: boolean
}) {
  const rpc = useRpc()
  const queryClient = useQueryClient()

  // ── Permission mode ───────────────────────────────────────────────────────
  // This browser's choice lives in the shared reactive store; the mode the
  // setting gives comes from config.get. `unavailable` latches after a 403
  // from the Control endpoint.
  const choice: PermissionChoice =
    permissionModeOf(useApprovals((s) => s.elevatedMode)) || 'default'
  const [unavailable, setUnavailable] = useState(false)
  const [confirmOpen, setConfirmOpen] = useState(false)

  // config.get — router state + the configured permission mode.
  const configQuery = useQuery<ConfigGetResponse>({
    queryKey: ['config.get', 'chat-toolbar'],
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<ConfigGetResponse>('config.get')
    },
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
  })
  const inherited: PermissionMode | '' = configQuery.data
    ? configuredPermissionMode(configQuery.data.permissions)
    : ''

  // POST the choice to the Control endpoint under its public name
  // (`permissionMode`: ask | auto | bypass | default). A 403 latches
  // `unavailable`, clears the stored choice, and toasts once. Any other
  // failure toasts the error.
  const syncPermissionMode = useCallback(
    async (permissionMode: PermissionChoice) => {
      if (!sessionKey || unavailable) return
      try {
        const url = apiUrl('/api/elevated-mode')
        const resp = await fetch(url, {
          method: 'POST',
          headers: authenticatedHeaders(url, { 'Content-Type': 'application/json' }),
          credentials: 'same-origin',
          body: JSON.stringify({ sessionKey, permissionMode }),
        })
        if (resp.status === 403) {
          // connection not admitted: latch disabled, clear cache.
          setUnavailable(true)
          setBrowserPermissionChoice('default')
          toast.warning(t('chat.permissionModeUnavailable'), { duration: 4000 })
          return
        }
        if (!resp.ok) throw new Error('HTTP ' + resp.status)
        // Bypass permissions answers what was waiting for this session;
        // re-read the queue now so the badge and dialog follow at once.
        const payload = await resp.json().catch(() => ({}))
        if (payload?.resolvedPending) {
          void approvalMonitor.pollNow()
        }
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err)
        toast.error(t('chat.permissionModeSyncFailed', { message }), { duration: 3500 })
      }
    },
    [sessionKey, unavailable],
  )

  // Persist through the shared store (localStorage + reactive slice), then
  // sync to the endpoint. Bypass permissions toasts as a warning.
  const applyPermissionChoice = useCallback(
    (next: PermissionChoice) => {
      const stored = setBrowserPermissionChoice(next)
      const label =
        stored === 'default'
          ? permissionChoiceOptions(inherited)[0]!.label
          : permissionChoiceLabel(stored)
      const text = t('chat.permissionModeSet', { mode: label })
      if (stored === 'bypass') toast.warning(text, { duration: 2500 })
      else toast.info(text, { duration: 2500 })
      void syncPermissionMode(stored)
    },
    [inherited, syncPermissionMode],
  )

  // Bypass permissions is confirmed first; every other choice applies at
  // once. When latched unavailable, a click just re-toasts the reason.
  const onModeSelect = useCallback(
    (next: PermissionChoice) => {
      if (unavailable) {
        toast.warning(t('chat.permissionModeUnavailable'), { duration: 4000 })
        return
      }
      if (next === choice) return
      if (next === 'bypass') {
        setConfirmOpen(true)
        return
      }
      applyPermissionChoice(next)
    },
    [unavailable, choice, applyPermissionChoice],
  )

  // ── Pilot Router toggle ───────────────────────────────────────────────────
  // the switch is checked only when enabled AND phase=full.
  const routerEnabled =
    !!configQuery.data?.agentos_router?.enabled &&
    configQuery.data?.agentos_router?.rollout_phase === 'full'
  // Optimistic mirror so the switch flips immediately, reverting on failure.
  const [routerPending, setRouterPending] = useState<boolean | null>(null)
  const routerChecked = routerPending ?? routerEnabled

  // patch agentos_router.enabled + rollout_phase, revert on
  // failure.
  // ── Plan mode ─────────────────────────────────────────────────────────────
  // Per-session flag in gateway process memory (PlanModeStore); read back on
  // mount so a reopened popover reflects the real state, not a guess.
  const planQuery = useQuery<{ planMode?: boolean }>({
    queryKey: ['plan.mode.get', sessionKey],
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<{ planMode?: boolean }>('plan.mode.get', { key: sessionKey })
    },
    enabled: !!sessionKey,
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
  })
  const planChecked = !!planQuery.data?.planMode

  const onPlanToggle = useCallback(
    async (next: boolean) => {
      if (!sessionKey) return
      try {
        await rpc.call('plan.mode.set', { key: sessionKey, mode: next ? 'on' : 'off' })
        toast.info('Plan mode: ' + (next ? 'ON' : 'OFF'))
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err)
        toast.error('Failed to toggle plan mode: ' + message, { duration: 3500 })
      }
      await queryClient.invalidateQueries({ queryKey: ['plan.mode.get', sessionKey] })
    },
    [rpc, sessionKey, queryClient],
  )

  const onRouterToggle = useCallback(
    async (next: boolean) => {
      setRouterPending(next)
      try {
        await rpc.call('config.patch.safe', {
          patches: {
            'agentos_router.enabled': next,
            'agentos_router.rollout_phase': next ? 'full' : 'observe',
          },
        })
        toast.info('Pilot Router: ' + (next ? 'ON' : 'OFF'))
        // Both Toolbar and the imperative transcript keep a config.get query.
        // Invalidate the shared prefix so history strips rebuild against the
        // new operator state instead of leaving the transcript registry stale.
        await queryClient.invalidateQueries({ queryKey: ['config.get'] })
        setRouterPending(null)
      } catch (err) {
        setRouterPending(null)
        const message = err instanceof Error ? err.message : String(err)
        toast.error('Failed: ' + message)
      }
    },
    [rpc, queryClient],
  )

  // ── Visual effects (router-fx) toggle ─────────────────────────────────────
  // markup + handler hydrate.
  // Reflects the router-fx engine's `_routerFx.enabled` (key `agentos-router-fx`,
  // shape {enabled}). Initial state: the live pref from the controller when
  // threaded in, else hydrated from localStorage (defaults ON like legacy).
  const [routerFxChecked, setRouterFxChecked] = useState<boolean>(() => {
    if (typeof routerFxEnabled === 'boolean') return routerFxEnabled
    const pref: RouterFxPref = { enabled: true, variant: 'default' }
    routerFxLoadPref(pref)
    return pref.enabled
  })

  // a focus/config refresh re-hydrates the browser-local
  // preference and updates the mounted switch without remounting the toolbar.
  useEffect(() => {
    if (typeof routerFxEnabled !== 'boolean') return
    // eslint-disable-next-line react-hooks/set-state-in-effect -- controlled external preference synchronization
    setRouterFxChecked(routerFxEnabled)
  }, [routerFxEnabled])

  const onRouterFxChange = useCallback(
    (next: boolean) => {
      setRouterFxChecked(next)
      if (onRouterFxToggle) {
        // The controller mutates its live pref + persists.
        onRouterFxToggle(next)
      } else {
        // Standalone: persist the exact `{enabled}` shape.
        routerFxSavePref({ enabled: next, variant: 'default' })
      }
      // user-visible confirmation.
      toast.info('Visual effects: ' + (next ? 'ON' : 'OFF'))
    },
    [onRouterFxToggle],
  )

  // ── Usage readout ─────────────────────────────────────────────────────────
  // (_loadCurrentSessionUsage) — the per-session token totals.
  const usageQuery = useQuery<SessionUsage | null>({
    queryKey: ['usage.status', sessionKey],
    queryFn: async () => {
      await rpc.waitForConnection()
      const usage = await rpc.call<UsageStatusResponse>('usage.status', { sessionKey })
      const row = findSessionUsage(usage?.sessions, sessionKey)
      return row ? normalizeSessionUsage(row) : null
    },
    enabled: !!sessionKey,
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
  })
  const usage = usageQuery.data ?? null

  // The mode in force drives the toolbar's hazard glow: Bypass permissions only.
  const bypass = (choice === 'default' ? inherited : choice) === 'bypass'

  return (
    <div className="chat-toolbar" data-bypass={bypass ? 'on' : undefined}>
      <div className="chat-toolbar-controls">
        <div className="chat-toolbar-row chat-toolbar-row--mode">
          <span className="chat-toolbar-row-label t-label">{t('chat.toolbarPermissionMode')}</span>
          <PermissionModePills
            choice={choice}
            inherited={inherited}
            unavailable={unavailable}
            onSelect={onModeSelect}
          />
        </div>

        <div className="chat-toolbar-row">
          <span className="chat-toolbar-row-label t-label">{t('chat.toolbarPilotRouter')}</span>
          <label className="chat-toggle" aria-label={t('chat.toolbarPilotRouter')}>
            <input
              type="checkbox"
              checked={routerChecked}
              onChange={(e) => void onRouterToggle(e.target.checked)}
            />
            <span className="chat-toggle-track" aria-hidden="true">
              <span className="chat-toggle-thumb" />
            </span>
          </label>
        </div>

        <div className="chat-toolbar-row">
          <span className="chat-toolbar-row-label t-label">{t('chat.toolbarPlanMode')}</span>
          <label className="chat-toggle" aria-label={t('chat.toolbarPlanMode')}>
            <input
              type="checkbox"
              checked={planChecked}
              onChange={(e) => void onPlanToggle(e.target.checked)}
            />
            <span className="chat-toggle-track" aria-hidden="true">
              <span className="chat-toggle-thumb" />
            </span>
          </label>
        </div>

        {showVisualEffects ? (
          <div className="chat-toolbar-row">
            <span className="chat-toolbar-row-label t-label">{t('chat.toolbarVisualEffects')}</span>
            <label className="chat-toggle" aria-label={t('chat.toolbarVisualEffects')}>
              <input
                type="checkbox"
                checked={routerFxChecked}
                onChange={(e) => onRouterFxChange(e.target.checked)}
              />
              <span className="chat-toggle-track" aria-hidden="true">
                <span className="chat-toggle-thumb" />
              </span>
            </label>
          </div>
        ) : null}
      </div>

      <div className="chat-toolbar-usage" role="group" aria-labelledby="chat-toolbar-usage-title">
        <div id="chat-toolbar-usage-title" className="chat-toolbar-usage-title t-label">
          {t('chat.toolbarUsageTitle')}
        </div>
        {usage ? (
          <>
            <div className="chat-toolbar-usage-model">
              <span className="t-label">{t('chat.toolbarModel')}</span>
              <span
                className="chat-toolbar-usage-model-value t-data"
                title={usage.model || t('chat.toolbarModelUnreported')}
              >
                {usage.model || t('chat.toolbarModelUnreported')}
              </span>
            </div>
            <div className="chat-toolbar-usage-metrics" data-has-cost={usage.cost != null}>
              <span className="chat-toolbar-usage-metric">
                <span className="t-label">in</span>
                <span className="t-data">{tokens(usage.input)}</span>
              </span>
              <span className="chat-toolbar-usage-metric">
                <span className="t-label">{t('chat.toolbarOut')}</span>
                <span className="t-data">{tokens(usage.output)}</span>
              </span>
              {usage.cost != null ? (
                <span className="chat-toolbar-usage-metric">
                  <span className="t-label">{t('chat.toolbarCost')}</span>
                  <span className="t-data">${usage.cost.toFixed(4)}</span>
                </span>
              ) : null}
            </div>
          </>
        ) : (
          <span className="chat-toolbar-usage-empty t-label">{t('chat.toolbarNoUsage')}</span>
        )}
      </div>

      <AnimatePresence>
        {confirmOpen ? (
          <ModalShell
            role="alertdialog"
            labelledBy="chat-bypass-confirm-title"
            describedBy="chat-bypass-confirm-body"
            overlayClassName="chat-modal-overlay"
            className="chat-modal"
            onClose={() => setConfirmOpen(false)}
          >
            <h2 id="chat-bypass-confirm-title" className="t-display">
              {t('chat.bypassConfirmTitle')}
            </h2>
            <div id="chat-bypass-confirm-body" className="chat-modal-body">
              <p>{permissionBypassWarning()}</p>
              <p>{t('chat.bypassConfirmNote')}</p>
            </div>
            <div className="chat-modal-actions">
              <Button type="button" variant="outline" onClick={() => setConfirmOpen(false)}>
                {t('common.cancel')}
              </Button>
              <Button
                type="button"
                variant="destructive"
                onClick={() => {
                  setConfirmOpen(false)
                  applyPermissionChoice('bypass')
                }}
              >
                {t('chat.bypassConfirmAction')}
              </Button>
            </div>
          </ModalShell>
        ) : null}
      </AnimatePresence>
    </div>
  )
}
