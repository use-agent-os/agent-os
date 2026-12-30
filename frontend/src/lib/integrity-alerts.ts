/**
 * `trading.integrity.alert`: something the gateway had sealed no longer matches
 * its seal, and the gateway refused to act on it. The attention inbox lists each
 * one as an `integrity` issue (runtime-issues.ts).
 *
 * The gateway announces an order, a plan or a trigger once and offers no read of
 * it afterwards, so those stay until the owner dismisses them. They are kept in
 * localStorage, per gateway, because a reload would otherwise lose them. The
 * paired devices can be read (`devices.list`): that alert goes once the gateway
 * says its list is verified, and can only be dismissed where the read is refused.
 *
 * In the initial bundle on purpose: the gateway sends a standing alert right
 * after the hello, before a module loaded on that hello could listen.
 */
import { create } from 'zustand'
import { useDismissedIssues, type RuntimeIssue } from '@/lib/runtime-issues'
import { useRuntimeSignals } from '@/lib/runtime-signals'

export const INTEGRITY_ALERTS_KEY = 'agentos.integrityAlerts'

/** What failed its check. `other`: a kind this version does not know. */
export type IntegrityKind = 'order' | 'mandate' | 'trigger' | 'devices' | 'other'

const KINDS: ReadonlySet<unknown> = new Set(['order', 'mandate', 'trigger', 'devices'])

export interface IntegrityAlert {
  kind: IntegrityKind
  /** The order, plan or trigger; '' when the gateway's id is not a plain one. */
  id: string
  /** The gateway would not say whether it still stands, so it can be dismissed. */
  unreadable?: boolean
}

/** Newest kept; past this the list says nothing more than its first rows do. */
const MAX_ALERTS = 50

export const useIntegrityAlerts = create<{
  /** The gateway the alerts are from ('' before the first hello). */
  gateway: string
  alerts: readonly IntegrityAlert[]
}>(() => ({ gateway: '', alerts: [] }))

/**
 * Only the kind and the id are taken from the frame. Its message is written for
 * a log, and nothing in it is shown.
 */
export function integrityAlert(raw: unknown): IntegrityAlert {
  const p = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>
  const kind = KINDS.has(p.kind) ? (p.kind as IntegrityKind) : 'other'
  const id = typeof p.id === 'string' && /^[\w.-]{1,64}$/.test(p.id) ? p.id : ''
  return { kind, id }
}

const same = (a: IntegrityAlert, b: IntegrityAlert) => a.kind === b.kind && a.id === b.id

function stored(): Record<string, unknown> {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(INTEGRITY_ALERTS_KEY) || '{}')
    return raw && typeof raw === 'object' ? { ...raw } : {}
  } catch {
    return {}
  }
}

function storedFor(gateway: string): IntegrityAlert[] {
  const list = stored()[gateway]
  return Array.isArray(list) ? list.slice(0, MAX_ALERTS).map(integrityAlert) : []
}

function update(change: (alerts: readonly IntegrityAlert[]) => IntegrityAlert[]): void {
  const { gateway, alerts } = useIntegrityAlerts.getState()
  const next = change(alerts).slice(0, MAX_ALERTS)
  useIntegrityAlerts.setState({ alerts: next })
  const all = stored()
  if (next.length > 0) all[gateway] = next.map(({ kind, id }) => ({ kind, id }))
  else delete all[gateway]
  try {
    localStorage.setItem(INTEGRITY_ALERTS_KEY, JSON.stringify(all))
  } catch {
    /* storage unavailable: the alert still holds for this page */
  }
}

/**
 * Dismiss an issue from either host's list. An integrity alert is taken off for
 * good: the gateway will not repeat it, and if the same thing fails again that
 * is a new alert, which has to show.
 */
export function dismissIssue(issue: RuntimeIssue): void {
  if (issue.kind !== 'integrity') useDismissedIssues.getState().dismiss(issue.id)
  else update((alerts) => alerts.filter((a) => `issue:integrity:${a.kind}:${a.id}` !== issue.id))
}

interface AlertRpc {
  readonly currentUrl: string
  on(event: string, handler: (...args: unknown[]) => void): () => void
  call<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T>
}

/** Listen on one connection, for the life of the page. Returns the disposer. */
export function bindIntegrityAlerts(rpc: AlertRpc): () => void {
  /** Ask whether the paired devices still fail their check, if that is listed. */
  const readDevices = async (): Promise<void> => {
    const held = useIntegrityAlerts.getState().alerts.find((a) => a.kind === 'devices')
    if (!held) return
    // An alert that arrived while this read was out is newer than its answer.
    const settle = (next: IntegrityAlert | null) =>
      update((alerts) => alerts.flatMap((a) => (a !== held ? [a] : next ? [next] : [])))
    try {
      const { state } = await rpc.call<{ state?: unknown }>('devices.list', {})
      // `provisional` is a file nobody has checked yet: no reason to say it is fine.
      settle(state === 'verified' ? null : { kind: held.kind, id: held.id })
    } catch (error) {
      // A refusal has a code. A dropped socket has none, and the next hello asks again.
      if (typeof (error as { code?: unknown } | null)?.code === 'string') {
        settle({ ...held, unreadable: true })
      }
    }
  }

  const offs = [
    rpc.on('_hello', () => {
      const gateway = rpc.currentUrl.split('?')[0]!
      if (gateway !== useIntegrityAlerts.getState().gateway) {
        useIntegrityAlerts.setState({ gateway, alerts: storedFor(gateway) })
      }
      void readDevices()
    }),
    rpc.on('trading.integrity.alert', (payload) => {
      const alert = integrityAlert(payload)
      update((alerts) => [alert, ...alerts.filter((a) => !same(a, alert))])
      if (alert.kind === 'devices') void readDevices()
    }),
    // With the doctor report: every couple of minutes, and on the inbox's Re-check.
    useRuntimeSignals.subscribe((next, prev) => {
      if (next.doctor !== prev.doctor && next.doctor !== null) void readDevices()
    }),
  ]
  // Dismissed in another tab.
  const onStorage = (event: StorageEvent) => {
    if (event.key !== INTEGRITY_ALERTS_KEY) return
    useIntegrityAlerts.setState((s) => ({ alerts: storedFor(s.gateway) }))
  }
  window.addEventListener('storage', onStorage)
  return () => {
    offs.forEach((off) => off())
    window.removeEventListener('storage', onStorage)
  }
}
