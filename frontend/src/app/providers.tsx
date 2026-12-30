import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { fallbackBootstrap, fetchBootstrap, resolveWsUrl, type Bootstrap } from '@/lib/bootstrap'
import { WsRpcClient } from '@/lib/ws-rpc'
import { useConnection } from '@/stores/connection'
import { connectWithOperatorProof } from '@/lib/operator-connect'
import { initTheme } from '@/stores/theme'
import { initLocale, t } from '@/i18n'
import { approvalMonitor } from '@/services/approval-monitor'
import { noteRead, onAttentionRefresh, type AttentionSource } from '@/lib/attention-reads'
import { bindPendingQuestions, loadPendingQuestions } from '@/lib/pending-questions'
import { bindIntegrityAlerts } from '@/lib/integrity-alerts'
import { bindRuntimeSignals } from '@/lib/runtime-signals'
import { loadOnHello } from '@/lib/load-on-hello'
import type { RpcState } from '@/lib/ws-rpc'
import { KeyboardShortcutProvider, type ShortcutHelpRenderer } from '@/components/KeyboardShortcuts'
import { restorePasskeyToken, readStoredWsUrl } from '@/lib/credentials'
import { bindGatewaySocket } from '@/lib/api-origin'
import { bindDeviceGate, useDeviceGate } from '@/lib/device-gate'

// Exported so an off-gateway host (the desktop shell) can supply its own
// connected client to the same hooks and views.
export const RpcContext = createContext<WsRpcClient | null>(null)
export const BootstrapContext = createContext<Bootstrap | null>(null)

export function useRpc(): WsRpcClient {
  const rpc = useContext(RpcContext)
  if (!rpc) throw new Error('useRpc outside AppProviders')
  return rpc
}

export function useBootstrap(): Bootstrap {
  const b = useContext(BootstrapContext)
  if (!b) throw new Error('useBootstrap outside AppProviders')
  return b
}

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 5_000, retry: 1 } },
})

export function AppProviders({
  children,
  shortcutHelp,
}: {
  children: ReactNode
  /** Replaces the built-in shortcut sheet (the rebuilt web console's own dialog). */
  shortcutHelp?: ShortcutHelpRenderer
}) {
  const [bootstrap, setBootstrap] = useState<Bootstrap | null>(null)
  const [rpc] = useState(() => new WsRpcClient())

  useEffect(() => {
    initTheme()
    // Constant today. When the gateway starts advertising a locale this becomes
    // setLocale(b.locale) inside the bootstrap.then below, before setBootstrap.
    initLocale()
    let cancelled = false
    const unsubscribe = rpc.on('_state', (s) => useConnection.getState().setState(s as RpcState))
    // REST calls (approvals, uploads, artifacts) follow the gateway this
    // socket is connected to, which a switch can make another origin.
    const unbindHttp = bindGatewaySocket(rpc)
    // Whether the gateway wants a paired device from this browser, and got one.
    const unbindDevices = bindDeviceGate(rpc)
    // A paired browser signs what the gateway refuses unsigned, with its
    // passkey, after showing what is signed. Loaded when first needed.
    rpc.setRequestSigner(async (method, params, call) => {
      if (useDeviceGate.getState().via !== 'device_session') return null
      const { signWithPasskey } = await import('@/lib/passkey-request')
      return signWithPasskey(method, params, call)
    })
    // The truth badge and the attention inbox read what this connection sees:
    // frame age, refused handshakes, doctor/ready, presented ask_user questions.
    const unbindSignals = bindRuntimeSignals(rpc)
    const unbindIntegrity = bindIntegrityAlerts(rpc)
    const unbindQuestions = bindPendingQuestions(rpc)
    // Questions asked before this connection (a reload, a reconnect).
    const offQuestionsLoad = rpc.on('_hello', () => void loadPendingQuestions(rpc))
    const offQuestionsRefresh = onAttentionRefresh('questions', () => loadPendingQuestions(rpc))
    // A sync module that did not load has read nothing, which is not the same
    // as an empty list. Once loaded, it registers its own refresh.
    const notLoaded = (source: AttentionSource) => (retry: () => void) => {
      noteRead(source, Date.now(), true)
      onAttentionRefresh(source, retry)
    }
    // People asking to message a pairing channel (read on hello and on
    // `activity.changed` "pairing"), and MCP servers waiting for a sign-in
    // (read on hello and whenever the doctor is re-read). Loaded on the first
    // hello like the activity inbox: the initial bundle only holds the stores
    // the badge reads. Web only: the desktop's attention panel does not list
    // them yet.
    let unbindPairing: (() => void) | null = null
    const offPairing = loadOnHello(
      rpc,
      () => import('@/lib/pairing-sync'),
      (m) => {
        if (cancelled) return
        unbindPairing = m.bindPairingRequests(rpc)
        void m.loadPairingRequests(rpc)
      },
      notLoaded('pairing'),
    )
    let unbindMcpSignIn: (() => void) | null = null
    const offMcpSignIn = loadOnHello(
      rpc,
      () => import('@/lib/mcp-sign-in'),
      (m) => {
        if (cancelled) return
        unbindMcpSignIn = m.bindMcpSignIn(rpc)
        void m.loadMcpSignIn(rpc)
      },
      notLoaded('mcp'),
    )
    // The gateway's inbox (ended children, failed runs), read on every hello
    // and again on `activity.changed`. Loaded on the first hello, which it
    // then reads for: the initial bundle only holds the store the badge reads.
    // A failed load is tried again on the next hello.
    let unbindActivity: (() => void) | null = null
    const offActivity = loadOnHello(
      rpc,
      () => import('@/lib/activity-sync'),
      (m) => {
        if (cancelled) return
        unbindActivity = m.bindActivityInbox(rpc)
        void m.loadActivityInbox(rpc)
      },
      notLoaded('activity'),
    )
    // Setup proposals an agent filed, and whether this console is the operator
    // (the gateway says so in its hello). Loaded on the first hello: the
    // initial bundle only holds the small store the attention badge reads.
    let stopSetup: (() => void) | null = null
    const offSetup = loadOnHello(
      rpc,
      () => import('@/lib/setup-sync'),
      (m, hello) => {
        if (!cancelled) stopSetup = m.startSetupSync(rpc, hello)
      },
      notLoaded('setup'),
    )
    // GitHub tickets that need the owner (read on hello and on `work.changed`).
    let unbindTickets: (() => void) | null = null
    const offTickets = loadOnHello(
      rpc,
      () => import('@/lib/waiting-tickets-sync'),
      (m) => {
        if (cancelled) return
        unbindTickets = m.bindWaitingTickets(rpc)
        void m.loadWaitingTickets(rpc)
      },
      notLoaded('github'),
    )
    fetchBootstrap()
      // Legacy served bootstrap inline (it could not fail): the shell always
      // rendered and _autoConnect used the location-derived default WS URL with
      // infinite WS reconnect backoff. A
      // transient /api/bootstrap failure must never wedge the app on the
      // "Connecting…" placeholder.
      .catch(() => fallbackBootstrap())
      .then((b) => {
        if (cancelled) return
        setBootstrap(b)
        // URL override from localStorage; the auth token
        // lives in sessionStorage (per-tab session tier, NOT localStorage).
        // Both reads tolerate storage access errors like legacy.
        const storedUrl = readStoredWsUrl()
        // Stored override wins verbatim (legacy loadConnectionSettings returned
        // it unchanged). Otherwise use the server-computed ws_url, but restore
        // the legacy location-derived scheme when a proxy drops x-forwarded-proto
        // and downgrades a same-host https page to ws:// (resolveWsUrl).
        const url = storedUrl || resolveWsUrl(b.ws_url)
        const token = restorePasskeyToken(url)
        // The proof goes to the console's own loopback/TLS gateway only.
        connectWithOperatorProof(rpc, url, token, () => !cancelled)
      })
    return () => {
      cancelled = true
      unsubscribe()
      unbindDevices()
      rpc.setRequestSigner(null)
      unbindHttp()
      unbindSignals()
      unbindIntegrity()
      unbindQuestions()
      offQuestionsLoad()
      offQuestionsRefresh()
      offPairing()
      unbindPairing?.()
      offMcpSignIn()
      unbindMcpSignIn?.()
      offActivity()
      unbindActivity?.()
      offSetup()
      stopSetup?.()
      offTickets()
      unbindTickets?.()
      rpc.disconnect()
    }
  }, [rpc])

  // approval_monitor.js — the global approval monitor follows the gateway's
  // pushed approval.requested / approval.resolved events on this client and
  // backfills over REST each time it (re)connects. Start it once on mount and
  // tear it down on unmount so it never outlives the app tree.
  useEffect(() => {
    approvalMonitor.start(rpc)
    return () => approvalMonitor.stop()
  }, [rpc])

  if (!bootstrap) return <div className="p-8 text-sm">{t('shell.connecting')}</div>

  return (
    <BootstrapContext.Provider value={bootstrap}>
      <RpcContext.Provider value={rpc}>
        <QueryClientProvider client={queryClient}>
          <KeyboardShortcutProvider renderHelp={shortcutHelp}>{children}</KeyboardShortcutProvider>
        </QueryClientProvider>
      </RpcContext.Provider>
    </BootstrapContext.Provider>
  )
}
