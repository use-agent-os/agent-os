// Shared harness for the web shell's tests: the real route tree under a
// FakeRpc that answers the shell's list calls.
import { useActivityInbox } from '@/lib/activity-inbox'
import { usePairingRequests } from '@/lib/pairing-requests'
import { useMcpSignIn } from '@/lib/runtime-issues'
import { useApprovals } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { webRoutes } from '@/web/app/WebApp'
import { useProvisionalSessions } from '@/web/shell/session-data'
import { resetShellForTests } from '@/web/shell/shell-store'
import { FakeRpc } from './fake-rpc'
import { renderRoutes } from './render-web'

export const NOW = Date.now()

export function sessionRow(
  key: string,
  extra: Record<string, unknown> = {},
): Record<string, unknown> & { key: string } {
  return { key, updated_at: NOW - 60_000, ...extra }
}

export function shellRpc(sessions: Record<string, unknown>[] = []): FakeRpc {
  return (
    new FakeRpc()
      .handle('sessions.list', () => ({ sessions: structuredClone(sessions) }))
      // As the gateway does: the pin lands on the row the next list returns.
      .handle('sessions.pin', (params: { key?: string; pinned?: boolean }) => {
        const row = sessions.find((s) => s.key === params.key)
        if (!row) throw new Error(`Session not found: ${params.key}`)
        const pinned = params.pinned !== false
        row.pinned = pinned
        row.pinned_at = pinned ? Date.now() : null
        return { key: params.key, pinned, changed: true }
      })
      .handle('agents.list', {
        agents: [
          { id: 'main', name: 'main' },
          { id: 'research', name: 'research' },
        ],
      })
      // What the Home and Usage pages read, so a shell test can land on them quietly.
      .handle('doctor.status', { status: 'ok', ready: true, counts: {}, findings: [] })
      .handle('status', { uptime_seconds: 60, provider: 'openrouter' })
      .handle('config.get', {})
      .handle('usage.status', { sessions: [] })
      .handle('usage.quota', { harnesses: [], now: NOW / 1000, deferPct: 90 })
      .handle('cron.list', { jobs: [] })
  )
}

export function resetShellState(): void {
  localStorage.clear()
  sessionStorage.clear()
  resetShellForTests()
  useApprovals.getState().clear()
  useActivityInbox.getState().reset()
  usePairingRequests.getState().reset()
  useMcpSignIn.getState().set([])
  useProvisionalSessions.setState({ rows: [] })
  useConnection.getState().setState('connected')
}

export function renderShell(path = '/home', rpc: FakeRpc = shellRpc()) {
  return renderRoutes(webRoutes, { initialEntries: [path], rpc })
}
