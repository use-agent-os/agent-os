import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useEffect, useState, type ReactNode } from 'react'
import { toast } from 'sonner'
import { BootstrapContext, RpcContext } from '@/app/providers'
import { KeyboardShortcutProvider } from '@/components/KeyboardShortcuts'
import { initLocale } from '@/i18n'
import { fallbackBootstrap, fetchBootstrap, resolveWsUrl, type Bootstrap } from '@/lib/bootstrap'
import { WsRpcClient, type RpcState } from '@/lib/ws-rpc'
import { bindActivityInbox } from '@/lib/activity-sync'
import { bindPendingQuestions } from '@/lib/pending-questions'
import { bindIntegrityAlerts } from '@/lib/integrity-alerts'
import { bindRuntimeSignals } from '@/lib/runtime-signals'
import { startSetupSync } from '@/lib/setup-sync'
import { NO_TICKETS, useWaitingTickets } from '@/lib/waiting-tickets'
import { approvalMonitor } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { useTheme as useWebTheme } from '@/stores/theme'
import { bindDeviceLink } from '~/app/device-link'
import { clearGatewayLists } from '~/app/gateway-cache'
import { ApprovalDialog } from '~/components/approval/ApprovalDialog'
import { desktopApi } from '~/lib/desktop-api'
import { bindGitHubNeeds } from '~/lib/github-needs'
import { t, type MessageKey } from '~/i18n'
import { type DeviceHold, useDeviceAccess } from '~/stores/device-access'
import { useGateway } from '~/stores/gateway'
import { useSettings } from '~/stores/settings'
import { useUi } from '~/stores/ui'
import { useTheme } from '~/theme/theme-store'
import { PanelAwareToaster } from '~/views/workspace/toaster'

/** Same key the web console's http-auth reads for REST bearer tokens. */
const WS_TOKEN_KEY = 'agentos.wsToken'
/** Gateway default; the desktop never serves the console itself. */
const CONTROL_BASE = '/control'

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 5_000, retry: 1 } },
})

/** What to say about a connection held for pairing: it depends on why it is held. */
export function enrollToast(hold: DeviceHold | null): MessageKey {
  if (hold === 'not_confirmed') return 'settings.devices.enroll.toast.notConfirmed'
  if (hold === 'rejected') return 'settings.devices.enroll.toast.rejected'
  if (hold === 'host_mismatch') return 'settings.devices.enroll.toast.hostMismatch'
  return 'settings.devices.enroll.toast'
}

function emptyBootstrap(): Bootstrap {
  return {
    version: '',
    ws_url: '',
    auth_mode: '',
    base_path: CONTROL_BASE,
    features: { diagnostics: false },
  }
}

/**
 * The desktop counterpart of the web console's AppProviders. Same client,
 * same contexts, same hooks downstream; the difference is where the gateway
 * comes from. The console is served BY the gateway, so it connects to its own
 * origin. Here the main process owns the gateway and reports its URL through
 * the gateway store; every time that URL becomes reachable we point the
 * shared URL helpers at it (`window.__AGENTOS_ENV__`), fetch bootstrap and
 * connect. Losing the gateway disconnects; a new URL reconnects.
 */
export function GatewayProviders({ children }: { children: ReactNode }) {
  const [rpc] = useState(
    () =>
      new WsRpcClient({
        clientInfo: { id: 'agentos-desktop', platform: 'darwin', mode: 'desktop' },
      }),
  )
  const [bootstrap, setBootstrap] = useState<Bootstrap>(emptyBootstrap)
  const gatewayState = useGateway((s) => s.status.state)
  const gatewayUrl = useGateway((s) => s.status.url)
  const token = useSettings((s) => s.settings.gateway.token)
  const loadSettings = useSettings((s) => s.load)
  const resolvedTheme = useTheme((s) => s.resolved)

  useEffect(() => {
    void loadSettings()
  }, [loadSettings])

  // One-time wiring shared with the console: locale, the connection-state
  // mirror, and the runtime signals + pending questions the truth badge and
  // the attention panel read.
  useEffect(() => {
    initLocale()
    const offState = rpc.on('_state', (s) => useConnection.getState().setState(s as RpcState))
    const offSignals = bindRuntimeSignals(rpc)
    const offIntegrity = bindIntegrityAlerts(rpc)
    const offQuestions = bindPendingQuestions(rpc)
    // The gateway's inbox (ended children, failed runs), read again on `activity.changed`.
    const offActivity = bindActivityInbox(rpc)
    // GitHub tickets that need the owner, where the gateway has GitHub work.
    const offTickets = bindGitHubNeeds(rpc)
    // A gateway on another machine may ask for a paired device: this Mac's
    // key answers its challenge (main signs; see app/device-link.ts).
    const offDevice = bindDeviceLink(rpc)
    return () => {
      offState()
      offSignals()
      offIntegrity()
      offQuestions()
      offActivity()
      offTickets()
      offDevice()
    }
  }, [rpc])

  // A connection the gateway is holding for pairing can do nothing else:
  // say so once, with the way to the code field.
  const enroll = useDeviceAccess((s) => s.enroll)
  const hold = useDeviceAccess((s) => s.hold)
  useEffect(() => {
    if (!enroll) return
    toast.warning(t(enrollToast(hold)), {
      id: 'device-enroll',
      duration: Infinity,
      action: {
        label: t('settings.trading.readOnly.open'),
        onClick: () => useUi.getState().openSettings('gateway'),
      },
    })
    return () => {
      toast.dismiss('device-enroll')
    }
  }, [enroll, hold])

  // The transcript's chart theme reads the console's theme store; keep it in
  // step with the desktop's resolved appearance without running its initTheme
  // (which would fight the desktop's own <html data-theme> writer).
  useEffect(() => {
    useWebTheme.setState({ mode: resolvedTheme })
  }, [resolvedTheme])

  useEffect(() => {
    // Stopped, or pointed at another gateway: the tickets are the last one's.
    useWaitingTickets.setState(NO_TICKETS)
    if (gatewayState !== 'running' || !gatewayUrl) {
      rpc.disconnect()
      // Stopping, stopped or failed: the sidebar empties now, not whenever a
      // gateway next answers.
      clearGatewayLists(queryClient)
      return
    }
    window.__AGENTOS_ENV__ = { apiOrigin: gatewayUrl, controlBase: CONTROL_BASE }
    try {
      if (token) sessionStorage.setItem(WS_TOKEN_KEY, token)
      else sessionStorage.removeItem(WS_TOKEN_KEY)
    } catch {
      /* storage unavailable */
    }

    let cancelled = false
    // The operator secret is what tells the gateway this connection is the
    // user's app, not an agent's shell; without it (adopted or external
    // gateway) the gateway falls back to its own rules.
    // A renderer can be newer than the preload it runs under (dev reload,
    // mid-update): an older bridge has no operatorSecret, and that is a
    // connection without proof, not a crash.
    const bridge = desktopApi().gateway as { operatorSecret?: () => Promise<string | null> }
    const secretPromise =
      typeof bridge.operatorSecret === 'function'
        ? bridge.operatorSecret().catch(() => null)
        : Promise.resolve<string | null>(null)
    const app = desktopApi().app as { version?: () => Promise<string> } | undefined
    const versionPromise =
      typeof app?.version === 'function'
        ? app.version().catch(() => '')
        : Promise.resolve<string>('')
    Promise.all([
      fetchBootstrap().catch(() => fallbackBootstrap()),
      secretPromise,
      versionPromise,
    ]).then(([b, secret, version]) => {
      if (cancelled) return
      setBootstrap(b)
      if (version) rpc.setClientInfo({ version })
      rpc.connect(
        resolveWsUrl(b.ws_url),
        token || undefined,
        secret ? { operatorSecret: secret } : null,
      )
    })
    // Approvals arrive as pushed events on this client, with a REST backfill
    // against the same origin on every (re)connect; only worth running while
    // there is a gateway to ask.
    approvalMonitor.start(rpc)
    // Setup requests agents filed, and whether this connection is the operator
    // (the app's own spawn secret says so in the hello).
    const stopSetup = startSetupSync(rpc)
    return () => {
      cancelled = true
      approvalMonitor.stop()
      stopSetup()
      rpc.disconnect()
    }
  }, [rpc, gatewayState, gatewayUrl, token])

  return (
    <BootstrapContext.Provider value={bootstrap}>
      <RpcContext.Provider value={rpc}>
        <QueryClientProvider client={queryClient}>
          <KeyboardShortcutProvider>
            {children}
            <ApprovalDialog />
            <PanelAwareToaster />
          </KeyboardShortcutProvider>
        </QueryClientProvider>
      </RpcContext.Provider>
    </BootstrapContext.Provider>
  )
}
