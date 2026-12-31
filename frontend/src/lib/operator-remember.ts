/**
 * Remembering this browser: what the operator's first unlock leaves behind, and
 * how it is listed and forgotten. Loaded on demand (the unlock form, the
 * redeemed link and Settings › Approvals); the initial bundle only reads the
 * stored proof (`operator-proof.ts`).
 */
import {
  readOperatorProof,
  readOperatorSecret,
  storeOperatorProof,
  storeOperatorSecret,
} from '@/lib/operator-proof'
import { unlockState, useOperatorStanding } from '@/lib/operator-standing'
import { useDeviceGate } from '@/lib/device-gate'
import type { WsRpcClient } from '@/lib/ws-rpc'

type RememberRpc = Pick<WsRpcClient, 'call'>

/** One remembered browser, as the gateway lists it (never the proof itself). */
export interface RememberedBrowser {
  id: string
  label: string
  createdAt: number
  lastUsedAt: number
  expiresAt: number
  /** The one asking: this browser. */
  current: boolean
}

/** A short name for this browser ("Chrome on Linux") for the gateway's list. */
export function browserLabel(ua: string = navigator.userAgent, platform = ''): string {
  const browser = /Edg\//.test(ua)
    ? 'Edge'
    : /OPR\/|Opera/.test(ua)
      ? 'Opera'
      : /Firefox\//.test(ua)
        ? 'Firefox'
        : /Chrome\/|Chromium\//.test(ua)
          ? 'Chrome'
          : /Safari\//.test(ua)
            ? 'Safari'
            : 'Browser'
  const os = /Android/.test(ua)
    ? 'Android'
    : /iPhone|iPad|iPod/.test(ua)
      ? 'iOS'
      : /Mac OS X|Macintosh/.test(ua)
        ? 'macOS'
        : /Windows/.test(ua)
          ? 'Windows'
          : /Linux|X11/.test(ua) || /linux/i.test(platform)
            ? 'Linux'
            : ''
  return os ? `${browser} on ${os}` : browser
}

/**
 * The console was unlocked with the pasted secret: exchange it for a proof the
 * gateway remembers, keep that, and drop the secret (it rotates at every boot).
 * Returns whether the browser is now remembered.
 */
export async function rememberThisBrowser(rpc: RememberRpc): Promise<boolean> {
  if (!readOperatorSecret() || readOperatorProof()) return false
  // A paired browser would have to sign this, and nobody tapped anything:
  // a signing sheet that opens by itself is not shown. Its passkey is its
  // standing; it needs no remembered proof.
  if (useDeviceGate.getState().via === 'device_session') return false
  try {
    const res = await rpc.call<{ proof?: string }>('operator.session.remember', {
      label: browserLabel(),
    })
    if (typeof res?.proof !== 'string' || !res.proof) return false
    storeOperatorProof(res.proof)
    storeOperatorSecret(null)
    return true
  } catch {
    return false
  }
}

let pasted: (() => void) | null = null

/**
 * A secret was just pasted: once the gateway accepts it, trade it (`rememberThisBrowser`),
 * one time. It waits outside of the form, which is gone when the answer is there. A refused
 * secret is never traded, and nothing is tried again when the trade fails: the browser is
 * then unlocked for this tab only.
 */
export function rememberOnceAccepted(rpc: RememberRpc): void {
  pasted?.()
  pasted = useOperatorStanding.subscribe((standing) => {
    const state = unlockState(standing)
    if (state !== 'proved' && state !== 'rejected') return
    pasted?.()
    pasted = null
    if (state === 'proved') void rememberThisBrowser(rpc)
  })
}

export interface RememberedList {
  sessions: RememberedBrowser[]
  lifetimeDays: number
}

/** The remembered browsers; this one is marked `current` when it holds a proof. */
export async function listRemembered(rpc: RememberRpc): Promise<RememberedList> {
  const res = await rpc.call<Partial<RememberedList>>('operator.session.list', {
    ...(readOperatorProof() ? { proof: readOperatorProof() } : {}),
  })
  return { sessions: res?.sessions ?? [], lifetimeDays: res?.lifetimeDays ?? 30 }
}

/** Forget one browser by id. Forgetting this one also drops its stored proof. */
export async function forgetRemembered(
  rpc: RememberRpc,
  browser: RememberedBrowser,
): Promise<void> {
  await rpc.call('operator.session.forget', { id: browser.id })
  if (browser.current) storeOperatorProof(null)
}
