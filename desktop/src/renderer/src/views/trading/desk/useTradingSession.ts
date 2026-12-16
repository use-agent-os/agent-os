import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { useRpc } from '@/app/providers'
import { useOperatorStanding } from '@/lib/operator-standing'
import { sessionPath } from '~/components/sidebar/SessionRow'
import {
  ensureTradingSessionKey,
  readTradingAgentVersion,
  writeTradingAgentVersion,
  writeTradingSessionKey,
} from '~/stores/trading-ui'
import { syncTradingAgent, TRADING_AGENT_VERSION } from './agent'
import { mintTradingSessionKey } from './mode-logic'
/**
 * The desk's newest chat, remembered across launches; older ones stay in the
 * sidebar and still open at the desk. The session key is minted here under
 * the desk's own `trading` agent; the gateway creates the session
 * on the first send. The agent itself is the desktop's: it is created (or
 * brought up to this build's spec) the first time the desk is active.
 */

export function useTradingSession(active = true): {
  sessionKey: string
  /** Start over in a fresh chat; the old one stays in the sidebar. */
  startFresh: () => void
} {
  const rpc = useRpc()
  const navigate = useNavigate()
  const [sessionKey, setSessionKey] = useState(() => ensureTradingSessionKey(mintTradingSessionKey))
  // The agent is written once per spec version; a failure (gateway busy,
  // registry read-only) leaves the stamp alone so the next launch retries.
  // The chat still works meanwhile: the gateway runs an unregistered agent
  // id with default tools, and the entry takes effect on the next turn.
  //
  // The registry is the operator's to write: a desktop that proved no operator
  // (it attached to a gateway it did not start, on this machine) is refused
  // `agents.create/update/files.set`, so it does not try. The desk then runs on
  // the gateway's defaults until the gateway is one this app started.
  const registryLocked = useOperatorStanding((s) => s.known && !s.proved)
  const syncingRef = useRef(false)
  useEffect(() => {
    if (!active || registryLocked || syncingRef.current) return
    if (readTradingAgentVersion() >= TRADING_AGENT_VERSION) return
    syncingRef.current = true
    void (async () => {
      try {
        await rpc.waitForConnection()
        await syncTradingAgent(rpc)
        writeTradingAgentVersion(TRADING_AGENT_VERSION)
      } catch {
        // Retried on the next launch.
      } finally {
        syncingRef.current = false
      }
    })()
  }, [rpc, active, registryLocked])

  const startFresh = useCallback(() => {
    const fresh = mintTradingSessionKey()
    writeTradingSessionKey(fresh)
    setSessionKey(fresh)
    // The desk's session is a route: the fresh chat is where we go next.
    void navigate(sessionPath(fresh), { replace: true })
  }, [navigate])

  return { sessionKey, startFresh }
}
